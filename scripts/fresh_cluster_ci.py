"""Explicit hosted-VM acquisition wrapper; retained rehearsal remains cache-only.

Only exact qualified official references are pulled, once each. No login, mirror,
cache, daemon configuration, broad prune or production input is accepted.
"""
from __future__ import annotations

import argparse
import contextvars
import hashlib
import json
import math
import os
import re
import resource
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import private_postgres_source as pg  # noqa: E402
from scripts import real_auth_recovery as recovery  # noqa: E402
from scripts import real_auth_stack as stack  # noqa: E402

ACTIVATION_REF = "refs/heads/cloud/synthetic-fresh-cluster-qualify-20261002"
TEMPLATE = ROOT / "docs/rehearsal/container-auth-qualified-20261002/full-manifest.json"
TEXT_LIMIT = 2 * 1024**2 - 64 * 1024
RUNTIME_AND_IMAGE_CLEANUP_SECONDS = 450  # 300 runtime + <=120 image checks + margin.
DEADLINE = contextvars.ContextVar("fresh_ci_deadline", default=None)
WORK_ALARM = contextvars.ContextVar("fresh_ci_work_alarm", default=False)
COMPATIBILITY = ROOT / "docs/rehearsal/container-auth-20261002/compatibility-result.json"
SCHEMA = "costflow.hosted_fresh_cluster_ci.v1"


def command(args, timeout=10, allow_absent=False):
    # Quiet pulls and private bounded capture: never publish vendor diagnostics.
    def limits():
        signal.pthread_sigmask(signal.SIG_SETMASK, [])
        resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024, 64 * 1024))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    deadline = DEADLINE.get()
    if deadline is not None:
        remaining = deadline - time.monotonic()
        pg.require(remaining > 0.01, "ci:absolute_deadline")
        timeout = min(timeout, remaining)
    with tempfile.TemporaryFile() as log, tempfile.TemporaryDirectory(prefix="cf-docker-config-") as config:
        try:
            result = subprocess.run(["docker", "--host", "unix:///var/run/docker.sock",
                "--config", config, *args], stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, timeout=timeout, check=False,
                env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
                preexec_fn=limits)
        except subprocess.TimeoutExpired:
            raise pg.Blocked("acquisition:command_timeout") from None
        log.seek(0)
        raw = log.read(64 * 1024)
    pg.require(len(raw) < 64 * 1024, "acquisition:output_limit")
    if result.returncode:
        if allow_absent:
            expected_error = ("Error response from daemon: No such image: " + args[-1]).encode()
            if raw.strip().splitlines() in ([b"[]", expected_error], [expected_error, b"[]"]):
                return None
        reason = "rate_limited" if any(s in raw.lower() for s in
            (b"429", b"toomanyrequests", b"too many requests", b"pull rate limit")) else "command_failed"
        raise pg.Blocked("acquisition:" + reason)
    return raw


def absent(reference):
    # Successful inspect is positive presence; only Docker's exact missing-image
    # classification permits absence. Daemon/permission/transport errors block.
    return command(["image", "inspect", reference], timeout=5, allow_absent=True) is None


def cleanup_images(journal):
    errors = []
    for entry in reversed(journal):
        if not entry.get("pull_completed"):
            # A timed-out daemon pull can leave unenumerable partial layers.
            # Never relabel that uncertainty as complete acquisition cleanup.
            errors.append(entry["service"] + ":pull_completion_unverified")
        try:
            if not absent(entry["reference"]):
                info = json.loads(command(["image", "inspect", entry["reference"]]))
                pg.require(len(info) == 1 and info[0]["Id"] == entry["image_id"],
                    "cleanup:image_identity_changed")
                command(["image", "rm", entry["reference"]], timeout=5)
            pg.require(absent(entry["reference"]) and absent(entry["image_id"]),
                "cleanup:image_not_absent")
        except Exception:
            errors.append(entry["service"] + ":image_cleanup_unverified")
    return {"complete": not errors, "errors": errors, "references_checked": len(journal),
        "scope": "positive exact image reference and ID absence; incomplete pulls remain uncertain",
        "disposal_policy": "ephemeral hosted VM teardown disposes daemon storage; teardown not observed here"}


def qualified_manifest(commit, tree):
    manifest = json.loads(TEMPLATE.read_text())
    evidence = manifest["compatibility_evidence"]
    data = COMPATIBILITY.read_bytes()
    recorded = json.loads(data)
    pg.require(hashlib.sha256(data).hexdigest() == evidence["sha256"]
        and recorded["source"] == evidence["source"]
        and recorded["run_id"] == evidence["run_id"]
        and recorded["image_ids"] == evidence["image_ids"]
        and recorded["status"] == "compatibility_probe_passed"
        and recorded["cleanup"]["complete"] is True, "acquisition:compatibility_evidence")
    evidence["path"] = str(COMPATIBILITY.relative_to(ROOT))
    manifest["approved_runtime_source"] = {"commit": commit, "tree": tree,
        "lock_manifest_sha256": stack.LOCK_MANIFEST_SHA}
    manifest["synthetic_fresh_cluster_approved"] = True
    manifest["execution_authority"] = "One parent-reviewed frozen hosted-VM fresh-cluster qualification"
    pg.require(not stack.manifest_blockers(manifest), "acquisition:manifest_contract")
    return manifest


def acquire(manifest, journal, persist, deadline):
    expected = manifest["compatibility_evidence"]["image_ids"]
    # A cold profile cannot silently consume a preinstalled image or mutate it.
    for name, image in manifest["images"].items():
        reference = stack.image_reference(name, image)
        pg.require(absent(reference) and absent(expected[name]), "acquisition:preexisting_image")
    for name, image in manifest["images"].items():
        pg.require(time.monotonic() + 120 + RUNTIME_AND_IMAGE_CLEANUP_SECONDS < deadline,
            "acquisition:cleanup_reserve")
        entry = {"service": name, "reference": stack.image_reference(name, image),
            "image_id": expected[name], "pull_completed": False}
        journal.append(entry)
        persist()  # Exact allowed removal targets exist before daemon mutation.
        command(["pull", "--quiet", "--platform", "linux/amd64", entry["reference"]], timeout=120)
        entry["pull_completed"] = True
        persist()
    observed = stack.local_images(manifest)
    pg.require(observed == expected, "acquisition:qualified_image_id_mismatch")
    return observed


def run(output, commit, tree, deadline):
    budget = pg.ci_budget(os.environ, expected_ref=ACTIVATION_REF)
    pg.require(isinstance(deadline, (int, float)) and math.isfinite(deadline)
        and 0 < deadline - time.monotonic() <= 26 * 60, "ci:bounded_absolute_deadline")
    pg.require(deadline > time.monotonic() + RUNTIME_AND_IMAGE_CLEANUP_SECONDS, "ci:cleanup_reserve")
    output = output.resolve()
    pg.require(output != ROOT and ROOT not in output.parents and not output.exists(), "ci:fresh_output")
    manifest = qualified_manifest(commit, tree)
    source = stack.verify_source(manifest)
    output.mkdir(mode=0o700)
    pending_receipt = output / "ci-receipt.pending"
    # A later failed correction must not expose an earlier green snapshot to
    # standalone validation. Keep this write-ahead guard until final delivery
    # and every required receipt write have completed successfully.
    try:
        pending_receipt.touch(mode=0o600, exist_ok=False)
    except OSError:
        raise pg.Blocked("ci:receipt_write_failed") from None
    journal = []
    receipt = {"schema": SCHEMA, "source": source, "ci_budget": budget, "status": "blocked",
        "real_auth_accepted": False, "synthetic_fresh_cluster_accepted": False,
        "production_restore_accepted": False, "release_qualified": False,
        "full_stack_qualified": False, "runtime_attempted": False, "images": journal}

    def persist():
        payload = json.dumps(receipt, indent=2)
        (output / "ci-receipt.json").write_text(payload)
        return payload

    stage = "headroom"
    receipt["cancellation"] = {"requested": False, "signals": []}

    def failed(error, failure_stage, fallback):
        code = str(error)
        code = code if isinstance(error, (pg.Blocked, stack.contract.RehearsalBlocked)) and re.fullmatch(
            r"[a-z][a-z0-9_]*(?::[a-z0-9_]+)+", code) else fallback
        error_type = next(kind.__name__ for kind in (pg.Blocked, stack.contract.RehearsalBlocked,
            OSError, KeyboardInterrupt, SystemExit, Exception, BaseException) if isinstance(error, kind))
        receipt.setdefault("failures", []).append({"stage": failure_stage, "code": code, "error_type": error_type})
        receipt.update(failure=code, failure_stage=failure_stage, error_type=error_type)
        receipt["real_auth_accepted"] = receipt["synthetic_fresh_cluster_accepted"] = False

    def cancelled(signum):
        cancellation = receipt["cancellation"]
        name = signal.Signals(signum).name
        if name not in cancellation["signals"]:
            cancellation["signals"].append(name)
        if not cancellation["requested"]:
            cancellation.update(requested=True, stage=stage)
            failed(pg.Blocked("ci:absolute_deadline" if signum == signal.SIGALRM else "ci:interrupted"),
                stage, "ci:interrupted")
        receipt["status"] = "failed"

    persist()
    token = DEADLINE.set(deadline)
    try:
        receipt["headroom"] = recovery.fresh_headroom()  # Before pulls or containers.
        stage = "acquisition"
        receipt["image_ids"] = acquire(manifest, journal, persist, deadline)
        pg.require(time.monotonic() + RUNTIME_AND_IMAGE_CLEANUP_SECONDS < deadline,
            "ci:runtime_cleanup_reserve")
        stage = "manifest"
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2))
        receipt["runtime_attempted"] = True
        stage = "runtime"
        runtime = stack.execute(manifest, output / "runtime", synthetic_fresh_cluster=True)
        receipt["status"] = runtime["status"]
        receipt["real_auth_accepted"] = runtime.get("real_auth_accepted") is True
        receipt["synthetic_fresh_cluster_accepted"] = runtime.get("synthetic_fresh_cluster_accepted") is True
        receipt["runtime_cleanup_complete"] = runtime.get("cleanup", {}).get("complete") is True
    except BaseException as error:
        receipt["status"] = "blocked" if not receipt["runtime_attempted"] else "failed"
        failed(error, stage, "ci:execution_failed")
        if isinstance(error, pg.Blocked) and str(error) in {"ci:interrupted", "ci:absolute_deadline"}:
            receipt["cancellation"].update(requested=True, stage=stage)
    finally:
        stage = "image_cleanup"
        receipt["image_cleanup"] = {"attempted": False, "complete": False,
            "errors": [], "references_checked": 0}
        saved = None
        try:
            with pg.defer_cancellation(on_cancel=cancelled):
                if WORK_ALARM.get():
                    signal.setitimer(signal.ITIMER_REAL, 0)
                receipt["image_cleanup"]["attempted"] = True
                try:
                    receipt["image_cleanup"].update(cleanup_images(journal))
                except BaseException as error:
                    failed(error, stage, "ci:image_cleanup_failed")
                    receipt["image_cleanup"]["errors"].append(receipt["failure"])
                if not receipt["image_cleanup"]["complete"]:
                    receipt["status"] = "cleanup_incomplete"
                if time.monotonic() >= deadline:
                    failed(pg.Blocked("ci:absolute_deadline"), stage, "ci:absolute_deadline")
                    receipt["status"] = "cleanup_incomplete"
                for sig in sorted(signal.sigpending().intersection(pg.CANCEL_SIGNALS)):
                    cancelled(sig)
                if receipt["cancellation"]["requested"]:
                    receipt["status"] = "failed"
                if receipt["status"] != "protocol_passed" or not receipt.get("runtime_cleanup_complete"):
                    receipt["real_auth_accepted"] = receipt["synthetic_fresh_cluster_accepted"] = False
                stage = "receipt"
                try:
                    saved = persist()  # Persist cleanup before cancellation is delivered.
                except BaseException as error:
                    failed(error, stage, "ci:receipt_write_failed")
                    receipt["status"] = "failed"
                    raise pg.Blocked("ci:receipt_write_failed") from None
        except pg.Blocked as error:
            if not receipt["cancellation"]["requested"] or str(error) not in {"ci:interrupted", "ci:absolute_deadline"}:
                raise
            # Delivery after successful cleanup is the expected cancellation
            # terminal. A request arriving during persistence needs a final
            # failed receipt; do not retry cleanup or extend its deadline.
            if saved != json.dumps(receipt, indent=2):
                try:
                    with pg.defer_cancellation(on_cancel=cancelled):
                        try:
                            persist()
                        except BaseException as write_error:
                            failed(write_error, "receipt", "ci:receipt_write_failed")
                            raise pg.Blocked("ci:receipt_write_failed") from None
                except pg.Blocked as delivery:
                    if str(delivery) not in {"ci:interrupted", "ci:absolute_deadline"}:
                        raise
        finally:
            DEADLINE.reset(token)
    try:
        pending_receipt.unlink()
    except OSError as error:
        failed(error, "receipt", "ci:receipt_write_failed")
        receipt["status"] = "failed"
        raise pg.Blocked("ci:receipt_write_failed") from None
    return receipt


def validate(output):
    pg.require(not os.path.lexists(output / "ci-receipt.pending"), "receipt:uncommitted")
    allowed = [output / name for name in ("ci-receipt.json", "manifest.json",
        "runtime/result.json", "runtime/owned-resources.json")]
    existing = [path for path in allowed if path.exists()]
    pg.require(output / "ci-receipt.json" in existing, "receipt:missing")
    pg.require(all(path.is_file() and not path.is_symlink() for path in existing)
        and sum(path.stat().st_size for path in existing) <= TEXT_LIMIT, "receipt:text_bound")
    for path in existing:
        json.loads(path.read_text())
    receipt = json.loads((output / "ci-receipt.json").read_text())
    pg.require(receipt.get("schema") == SCHEMA and receipt.get("status") in
        {"blocked", "failed", "cleanup_incomplete", "protocol_passed"}, "receipt:identity")
    pg.require(all(receipt.get(key) is False for key in
        ("production_restore_accepted", "release_qualified", "full_stack_qualified")), "receipt:scope")
    source = receipt.get("source", {})
    for key in ("head", "tree"):
        pg.require(re.fullmatch(r"[0-9a-f]{40}", str(source.get(key, ""))) is not None, "receipt:source")
    pg.require(source.get("python_version") == "3.13.7"
        and source.get("lock_manifest_sha256") == stack.LOCK_MANIFEST_SHA, "receipt:source")
    for env, key in (("FROZEN_SOURCE_SHA", "head"), ("FROZEN_SOURCE_TREE", "tree")):
        if os.environ.get(env):
            pg.require(os.environ[env] == source[key], "receipt:frozen_source")
    if receipt.get("failure") is not None:
        pg.require(re.fullmatch(r"[a-z][a-z0-9_]*(?::[a-z0-9_]+)+", receipt["failure"]) is not None,
            "receipt:sanitized_failure")
    if receipt.get("synthetic_fresh_cluster_accepted") is True:
        pg.require(existing == allowed, "receipt:complete_file_set")
        runtime = json.loads((output / "runtime/result.json").read_text())
        journal = json.loads((output / "runtime/owned-resources.json").read_text())
        journal_fields = {"run_id", "network", "network_creation_attempted", "containers", "processes", "ports"}
        pg.require(isinstance(journal, dict) and journal_fields <= journal.keys()
            and isinstance(journal.get("fresh_cluster_target"), dict)
            and journal_fields <= journal["fresh_cluster_target"].keys(), "receipt:owned_journal")
        manifest = json.loads((output / "manifest.json").read_text())
        proof = runtime.get("protocol", {}).get("synthetic_recovery", {})
        expected = manifest["compatibility_evidence"]["image_ids"]
        pg.require(manifest == qualified_manifest(source["head"], source["tree"]), "receipt:manifest")
        entries = receipt.get("images", [])
        pg.require(len(entries) == 4 and {entry["service"] for entry in entries} == set(expected)
            and all(entry.get("pull_completed") is True and entry["image_id"] == expected[entry["service"]]
                and entry["reference"] == stack.image_reference(entry["service"], manifest["images"][entry["service"]])
                for entry in entries)
            and receipt["image_cleanup"].get("errors") == []
            and receipt["image_cleanup"].get("references_checked") == 4, "receipt:acquisition_proof")
        for name, count in (("source", 4), ("target", 6)):
            owner = runtime["cleanup"][name]
            resources = owner["resources"]
            owned = journal if name == "source" else journal["fresh_cluster_target"]
            plan = runtime["owned_resource_plan"] if name == "source" else runtime["owned_resource_plan"]["target"]
            run_id = runtime["run_id"] if name == "source" else plan["run_id"]
            pg.require(re.fullmatch(r"[0-9a-f]{32}", str(run_id)) is not None
                and owned["run_id"] == run_id and owned["network"] == plan["network"] == "cf-auth-" + run_id
                and owned["network_creation_attempted"] is True
                and resources["network"]["name"] == owned["network"]
                and re.fullmatch(r"[0-9a-f]{64}", resources["network"].get("id", "")) is not None,
                "receipt:network_identity")
            wanted = {"cf-auth-" + run_id + "-" + service: image_id for service, image_id in expected.items()}
            pg.require(len(owned["containers"]) == 4 and len(set(plan["containers"])) == 4
                and set(plan["containers"]) == set(wanted)
                and {c["name"]:c["image_id"] for c in owned["containers"]} == wanted
                and {c["name"]:c["image_id"] for c in resources["containers"]} == wanted
                and len({c.get("id") for c in resources["containers"]}) == 4
                and all(re.fullmatch(r"[0-9a-f]{64}", c.get("id", "")) is not None for c in resources["containers"]),
                "receipt:container_identity")
            def process_identity(p, owner_name=name):
                pg.require(type(p.get("pid")) is int and p["pid"] > 0, "receipt:process_identity")
                created = p.get("create_time")
                pg.require((isinstance(created, (int, float)) and math.isfinite(created) and created > 0)
                    or (owner_name == "target" and p.get("port") is None and created is None), "receipt:process_identity")
                return p["pid"], created, p.get("port")
            recorded_processes = {process_identity(p) for p in owned["processes"]}
            removed_processes = {process_identity(p) for p in resources["processes"]}
            recorded_ports = {(p["service"], p["port"]) for p in owned["ports"]}
            removed_ports = {(p["service"], p["port"]) for p in resources["ports"]}
            pg.require(len(owned["processes"]) == len(recorded_processes) == count
                and recorded_processes == removed_processes
                and len(owned["ports"]) == len(recorded_ports) == 4 and recorded_ports == removed_ports
                and len({port for _, port in recorded_ports}) == 4
                and all(type(port) is int and 0 < port < 65536 for _, port in recorded_ports)
                and {p[2] for p in recorded_processes if p[2] is not None} == {port for _, port in recorded_ports},
                "receipt:process_listener_identity")
            pg.require(owner.get("complete") is True and owner.get("errors") == []
                and owner.get("private_files_absent") is True and owner.get("private_directory_absent") is True
                and len(resources["processes"]) == count and all(p.get("absent") is True for p in resources["processes"])
                and len(resources["containers"]) == 4 and all(c.get("absent") is True for c in resources["containers"])
                and {c["image_id"] for c in resources["containers"]} == set(expected.values())
                and resources["network"].get("absent") is True
                and len(resources["ports"]) == 4 and all(p.get("closed") is True and p.get("host") == "127.0.0.1"
                    for p in resources["ports"]), "receipt:positive_owned_cleanup")
        pg.require(runtime["cleanup"].get("overall_deadline_met") is True, "receipt:runtime_deadline")
        target_journal = journal["fresh_cluster_target"]
        pg.require(journal["run_id"] != target_journal["run_id"]
            and len({runtime["cleanup"][name]["resources"]["network"]["id"] for name in ("source", "target")}) == 2
            and len({c["id"] for name in ("source", "target") for c in runtime["cleanup"][name]["resources"]["containers"]}) == 8
            and len({p["port"] for owner in (journal, target_journal) for p in owner["ports"]}) == 8
            and len({(p["pid"], p["create_time"]) for owner in (journal, target_journal) for p in owner["processes"]}) == 10,
            "receipt:independent_owned_resources")
        pg.require(receipt.get("status") == runtime.get("status") == "protocol_passed"
            and receipt.get("real_auth_accepted") is True and receipt.get("runtime_attempted") is True
            and receipt.get("runtime_cleanup_complete") is True and receipt["image_cleanup"]["complete"] is True
            and runtime.get("real_auth_accepted") is True and runtime.get("synthetic_fresh_cluster_accepted") is True
            and runtime["cleanup"]["complete"] is True and runtime["source"] == source
            and manifest["approved_runtime_source"] == {"commit": source["head"], "tree": source["tree"],
                "lock_manifest_sha256": source["lock_manifest_sha256"]}
            and receipt["image_ids"] == runtime["image_ids"] == expected
            and all(proof.get(field) is True for field in recovery.FRESH_PROOF_FIELDS)
            and proof.get("tls_versions") == ["TLSv1.2", "TLSv1.3"]
            and runtime["protocol"]["protocol_checks"] == json.loads((ROOT /
                "docs/rehearsal/container-auth-qualified-20261002/full-result.json").read_text())[
                    "protocol"]["protocol_checks"], "receipt:complete_fresh_proof")
    else:
        pg.require(receipt.get("synthetic_fresh_cluster_accepted") is False
            and receipt.get("real_auth_accepted") is False, "receipt:false_acceptance")
    return existing


@contextmanager
def ci_signals(deadline):
    started = time.monotonic()
    pg.require(isinstance(deadline, (int, float)) and math.isfinite(deadline)
        and 0 < deadline - started <= 26 * 60, "ci:bounded_absolute_deadline")
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    effective = min(deadline, started + 15 * 60)
    if previous_timer[0] > 0:
        effective = min(effective, started + previous_timer[0])
    pg.require(effective - started > RUNTIME_AND_IMAGE_CLEANUP_SECONDS, "ci:cleanup_reserve")
    previous = {s: signal.getsignal(s) for s in pg.CANCEL_SIGNALS}
    def interrupted(signum, _frame):
        raise pg.Blocked("ci:absolute_deadline" if signum == signal.SIGALRM else "ci:interrupted")
    token = WORK_ALARM.set(True)
    try:
        for s in previous:
            signal.signal(s, interrupted)
        # Earlier caller alarms shorten work; 150 seconds remain for exact image
        # cleanup. Shared fresh runtime inherits this earlier work alarm.
        signal.setitimer(signal.ITIMER_REAL, effective - time.monotonic() - 150)
        yield effective
    finally:
        with pg.defer_cancellation():
            signal.setitimer(signal.ITIMER_REAL, 0)
            for s, handler in previous.items():
                signal.signal(s, handler)
            remaining = max(0.001, previous_timer[0] - (time.monotonic() - started)) if previous_timer[0] else 0
            signal.setitimer(signal.ITIMER_REAL, remaining, previous_timer[1])
            WORK_ALARM.reset(token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--absolute-deadline", type=float)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    if args.validate_only:
        validate(args.output)
        return 0
    with ci_signals(args.absolute_deadline) as deadline:
        result = run(args.output, args.source_commit, args.source_tree, deadline)
    validate(args.output)
    return 0 if result["synthetic_fresh_cluster_accepted"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
