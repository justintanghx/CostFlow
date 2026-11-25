"""Reviewed-input image-only controller. Linux only; no automatic evidence acceptance.

Preparation artifact: NEVER run on production before exact-byte real rehearsal.
The supplied accepted rehearsal hash is an external approval input, not self-attestation.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import signal
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from production_deploy_gate import load_production_deploy_gate
from release_io import LocalReleaseIO
from single_lock_release import (
    LOCK_PATH,
    SFH_CHOICES_CANDIDATE,
    SFH_IMAGE_ARTIFACTS,
    SFH_IMAGE_PAIRS,
    SFH_RECEIPT_UPDATE,
    locked_release,
    validate_inventory,
    verified_incumbent_binding,
)

UTC = timezone.utc  # noqa: UP017 -- production Python 3.10 has no datetime.UTC.

CURRENT = "sha256:886e1924079b739989c04807eabee1eb0af6b2e91d13c8aaed0bed2ef47caae1"
HISTORICAL = "sha256:06c9d894b73384f8bac59bcdb9e6506e82c6ede7e57c45b923810d3f2f399378"
# Classic Docker config IDs, not OCI index digests. Target load readback is pending.
CANDIDATE = "sha256:f0f860cb58d4fcb5fb14f60222008095f5310ba1bc0203b3523fb52df6bd09f6"
RECOVERY = "sha256:611961328f949190c6f9aee6d8556077fadafdf34b5a2d54c790f8a43c3fd69d"
SOURCE = (
    "5f0faa4db928ef81e2c94ce57e791ef8f196de02",
    "5178b5ecfcace3c1991a6d5bb4b0f551822f3fff",
    "9e412c4a4d6f6b38f3fad6e3e405c019f442b2bf34af9e5050573c41145d5a10",
)
RECOVERY_SOURCE = (
    "c0fdf09500e5f3901141df434a5ab18b2ccd85f5",
    "e8d5effa79aeaa570ba12edeed868759eb41b523",
    "d694a6928cb09f192673c0fe0f1a52532534afef7509a99f48a103ca894e56a6",
)
BRIDGE_LABELS = {
    "com.costflow.compatibility.base-commit": "815dfd3d71d264fe72127c27843f75948e28646c",
    "com.costflow.compatibility.base-oci-index": "sha256:a3c558c637e7a636c1ae61448fdc178631d8b36c54e131ee0ab78bebf0e13205",
    "com.costflow.compatibility.purpose": "rollback-summary-overlay-cancel-fix",
}
NAMES = ("costflow-business-api", "costflow-projection-job-executor")
SERVICES = ("business_api", "projection_job_executor")
GATEWAY = "supabase-kong"
ENV_KEYS = (
    "COSTFLOW_IMAGE_SOURCE_COMMIT",
    "COSTFLOW_IMAGE_SOURCE_TREE",
    "COSTFLOW_IMAGE_SOURCE_ARCHIVE_SHA256",
)
LABEL_KEYS = (
    "com.costflow.source.commit",
    "com.costflow.source.tree",
    "com.costflow.source.archive-sha256",
)
ARTIFACT_SHA256 = {
    "candidate": "13993241e72944560fb1f54f3c4e476fd3e6efd7d38382240345557899b435ee",
    "recovery": "f97d81208c33e6984b22604cc30a0d8a4a0c5b281cbb72adf979af981b16f6d0",
}


OPERATIONAL_MODULES = (
    "image_only_controller.py",
    "single_lock_release.py",
    "release_io.py",
    "production_deploy_gate.py",
    "artifact_identity.py",
    "backup_collector.py",
    "copy_extract.py",
    "rehearsal_entry.py",
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def fingerprint(value):
    return digest(json.dumps(value, sort_keys=True).encode())


def bound_json(path, expected):
    raw = Path(path).read_bytes()
    require(digest(raw) == expected, "Evidence hash mismatch")
    return json.loads(raw)


def environment(config):
    rows = config.get("Env") or []
    values = dict(row.split("=", 1) for row in rows)
    require(len(values) == len(rows), "Duplicate environment keys")
    return values


def runtime(d, forward=False):
    """Compare all runtime config except explicitly allowed image/provenance labels."""
    c = json.loads(json.dumps(d["Config"]))
    c.pop("Image", None)
    if c.get("Hostname") == d.get("Id", "")[:12]:
        c["Hostname"] = "<docker-generated>"
    c["Env"] = environment(c)
    if forward:
        for key in ENV_KEYS:
            c["Env"].pop(key, None)
    c["Labels"] = {
        k: v
        for k, v in (c.get("Labels") or {}).items()
        if not k.startswith("com.docker.compose.") and not (forward and k in LABEL_KEYS)
    }
    return {"config": c, "host": d["HostConfig"]}


def contract_admission(plan):
    from contract_production_admission import ContractProductionAdmission
    reference = plan['io']['evidence']['contract_qualification']
    return ContractProductionAdmission(plan, bound_json(reference['path'], reference['sha256']),
                                       root=Path(__file__).resolve().parents[1])


def publication_environment(plan):
    if "publication_environment" not in plan:
        return {}
    expected = {
        "BUSINESS_PROJECT_PUBLICATION_MODE": "deferred_v1",
        "BUSINESS_SCALAR_EDIT_MODE": "atomic_v1",
        "BUSINESS_SOURCE_FLOW_DELTAS": "1",
    }
    require(plan.get("operation") == "contract-091092" and
            plan["publication_environment"] == expected, "Invalid publication environment")
    return expected


def validate_bindings(plan):
    publication_environment(plan)
    incumbent = verified_incumbent_binding(plan)
    if plan.get("operation") == SFH_RECEIPT_UPDATE:
        require(incumbent is not None and plan.get("migration_free") is True
                and not {"contract_release_only", "publication_environment"} & plan.keys()
                and ("pristine_resume" not in plan or plan["candidate_image"] == SFH_CHOICES_CANDIDATE)
                and (plan.get("current_image"), plan.get("candidate_image")) in SFH_IMAGE_PAIRS
                and plan.get("current_image") == plan.get("recovery_image")
                and tuple(plan.get("source", ())) == SFH_IMAGE_ARTIFACTS[plan["candidate_image"]][0]
                and tuple(plan.get("recovery_source", ())) == SFH_IMAGE_ARTIFACTS[plan["recovery_image"]][0]
                and plan.get("artifact_sha256") == {
                    role: SFH_IMAGE_ARTIFACTS[plan[role + "_image"]][1] for role in ("candidate", "recovery")},
                "SFH receipt update must bind the exact schema-free candidate and incumbent")
        return
    if "contract_release_only" in plan:
        require(type(plan["contract_release_only"]) is bool and plan.get("operation") == "contract-091092",
                "Contract release-only flag requires the explicit 091/092 profile")
    if plan.get('operation') == 'contract-091092':
        contract_admission(plan)
        return
    require(plan.get("candidate_image") == CANDIDATE, "Candidate binding mismatch")
    require(plan.get("recovery_image") == RECOVERY, "Compatible recovery binding mismatch")
    require(tuple(plan.get("source", ())) == SOURCE, "Source mismatch")
    require(tuple(plan.get("recovery_source", ())) == RECOVERY_SOURCE, "Recovery source mismatch")
    require(plan.get("artifact_sha256") == ARTIFACT_SHA256, "Fixed archive binding mismatch")


def target_runtime(d, reverse=False, plan=None):
    """Validate exact provenance before excluding only approved metadata."""
    source = tuple(plan["recovery_source" if reverse else "source"]) if plan else (RECOVERY_SOURCE if reverse else SOURCE)
    require(
        tuple(environment(d["Config"]).get(k) for k in ENV_KEYS) == source,
        "Target provenance ENV mismatch",
    )
    require(
        tuple((d["Config"].get("Labels") or {}).get(k) for k in LABEL_KEYS) == source,
        "Target provenance labels mismatch",
    )
    value = json.loads(json.dumps(d))
    if reverse and (not plan or plan.get("operation") not in ("contract-091092", SFH_RECEIPT_UPDATE)):
        labels = value["Config"].get("Labels") or {}
        require(
            all(labels.get(k) == v for k, v in BRIDGE_LABELS.items()), "Bridge metadata mismatch"
        )
        for key in BRIDGE_LABELS:
            labels.pop(key)
    return runtime(value, True)


def override_services(reverse=False):
    source = RECOVERY_SOURCE if reverse else SOURCE
    return {
        service: {
            "image": RECOVERY if reverse else CANDIDATE,
            "pull_policy": "never",
            "environment": dict(zip(ENV_KEYS, source, strict=False)),
        }
        for service in SERVICES
    }


class UncertainCommandOutcome(RuntimeError):
    """Client termination does not prove a daemon mutation has terminated."""


def transaction(backend):
    """Single switch, bounded recovery. All exceptions after mutation recover once."""
    backend.preflight()
    contract_phase = getattr(backend, "contract_schema_phase", None)
    release_only = getattr(backend, "plan", {}).get("contract_release_only", False)
    receipt_update = getattr(backend, "plan", {}).get("operation") == SFH_RECEIPT_UPDATE
    if receipt_update:
        require(contract_phase is None, "Receipt-only update forbids any schema phase")
    if release_only:
        require(
            getattr(backend, "plan", {}).get("operation") == "contract-091092"
            and contract_phase is not None,
            "Release-only requires the admitted fixed schema phase",
        )
    write_exposure_started = False
    if contract_phase is not None:
        if backend.plan["io"].get("scope") != "isolated-rehearsal":
            from contract_production_admission import ContractProductionAdmission
            admission = getattr(contract_phase, "admission", None)
            require(type(admission) is ContractProductionAdmission,
                    "Fixed contract schema phase is not admitted on production")
            admission.guard(backend.release_io, backend.lock_owner)
            if release_only:
                require(admission.release_only, "Production contract release-only admission missing")
        elif release_only:
            require(contract_phase.admission is None
                    and backend.plan.get("target_kind") == "isolated-local-rehearsal",
                    "Release-only rehearsal must stay explicitly isolated")
    backend.prepare()
    backend.replacement_started = False
    contract_apply_entered = False
    try:
        backend.drain()
        backend.drained_readback()
        if receipt_update:
            backend.verify_applied_sfh_schema()
        if contract_phase is not None:
            contract_apply_entered = True
            try:
                contract_phase.apply(backend.lock_owner)
            except BaseException as exc:
                # Read-only reconciliation never retries the SQL or starts an image.
                if backend.plan.get("operation") == "contract-091092":
                    try:
                        contract_phase.reconcile(backend.lock_owner)
                    except BaseException:
                        pass
                # A lost database response cannot safely enter image recovery.
                raise UncertainCommandOutcome("Fixed schema phase requires readback") from exc
            contract_phase.candidate_started(backend.lock_owner)
        if release_only or receipt_update:
            # Candidate startup (not just public ingress) may resume durable work.
            # Persist the boundary under the release lock before the first start.
            backend.record("candidate_write_exposure_pending_manual_recovery_only")
            write_exposure_started = True
            if release_only and contract_phase.admission is not None:
                contract_phase.admission.candidate_write_exposure_started = True
            if release_only and verified_incumbent_binding(backend.plan) is not None:
                io = backend.release_io
                contract_phase.progress.mark_ordinary_window_may_write(
                    receipt_directory=backend.root,
                    approval_sha256=backend.plan["io"]["evidence"]["contract_qualification"]["sha256"],
                    deadline=io.deadline, clock=io.clock,
                )
        backend.replace(False)
        backend.verify(False)
        backend.restore_gateway()
        backend.verify(False)
        backend.smoke()
        backend.final_readback(False)
        if receipt_update:
            backend.verify_applied_sfh_schema()
        if contract_phase is not None:
            contract_phase.candidate_readback(backend.lock_owner, "exact_candidate_ready")
        backend.record("deployed_schema_image_only" if release_only else "deployed")
    except UncertainCommandOutcome:
        if contract_phase is not None and contract_phase.progress.state == "candidate_outcome_pending":
            contract_phase.candidate_readback(backend.lock_owner, "unknown")
        backend.uncertain_readback()
        backend.record("uncertain_operation_manual_readback_required")
        # Do not race an unfinished forward operation with rollback or start.
        raise
    except BaseException as error:
        if write_exposure_started:
            if contract_phase is not None and contract_phase.progress.state == "candidate_outcome_pending":
                contract_phase.candidate_readback(backend.lock_owner, "unknown")
            backend.uncertain_readback()
            backend.record("candidate_write_exposure_manual_recovery_required")
            raise
        pristine_contract_abort = (
            release_only and contract_phase is not None
            and isinstance(error, Exception)
            and not contract_apply_entered and not backend.replacement_started
        )
        if contract_phase is not None:
            if contract_phase.progress.state == "candidate_outcome_pending":
                contract_phase.candidate_readback(backend.lock_owner, "confirmed_failed")
            try:
                if pristine_contract_abort:
                    # This is restarting the same containers on their unchanged
                    # schema, never admitting post-DDL recovery or image rollback.
                    from single_lock_release import ORDINARY_WINDOW_MAY_WRITE

                    owner = backend.lock_owner
                    owner.assert_owned()
                    progress = contract_phase.progress
                    require(
                        contract_phase.attempted is False
                        and progress.state == "preparation" and progress.owner is None
                        and not getattr(progress, "ordinary_window_may_have_written", False),
                        "Original schema/action state is not pristine",
                    )
                    if contract_phase.admission is not None:
                        admission = contract_phase.admission
                        admission.guard(backend.release_io, owner)
                        require(
                            not admission.business_transition_started
                            and not admission.candidate_write_exposure_started,
                            "Contract transition may have written",
                        )
                    marker = backend.root / ORDINARY_WINDOW_MAY_WRITE
                    try:
                        marker.lstat()
                    except FileNotFoundError:
                        pass
                    else:
                        raise RuntimeError("Ordinary ingress may have written; no automatic recovery")
                    # Both existing read-only calls revalidate the DB/container,
                    # lock owner and session, then prove baseline schema only.
                    from contract_schema_executor import bind_existing_baseline

                    bind_existing_baseline(contract_phase.database.read_ledger(), contract_phase.root)
                    require(contract_phase.database.read_baseline_schema_absent() is True,
                            "Original schema could not be proven")
                else:
                    contract_phase.require_retained_schema_recovery(backend.lock_owner)
            except BaseException:
                backend.record("contract_recovery_not_qualified_manual_readback_required")
                raise
        if not backend.replacement_started:
            try:
                if pristine_contract_abort or receipt_update:
                    backend.resume_original(exact_original=True)
                else:
                    backend.resume_original()
                backend.record("aborted_original_restored")
            except BaseException:
                backend.record("original_restore_incomplete")
                raise
            raise
        backend.record("recovery_in_progress")
        try:
            backend.recover_ingress()
            backend.replace(True)
            backend.verify(True)
            backend.restore_gateway()
            backend.verify(True)
            backend.smoke(True)
            backend.final_readback(True)
            backend.record("rolled_back")
        except UncertainCommandOutcome:
            backend.uncertain_readback()
            backend.record("uncertain_recovery_manual_readback_required")
            raise
        except BaseException:
            backend.record("recovery_incomplete")
            raise
        raise


class DockerBackend:
    def __init__(self, plan, gate_path, gate_sha, *, release_io=None):
        validate_bindings(plan)
        incumbent = verified_incumbent_binding(plan)
        require(incumbent is None or release_io is not None,
                "Verified incumbent requires the live release owner and archive verifier")
        self.inventory = validate_inventory(
            plan.get("protected_inventory"), plan["candidate_image"], plan["recovery_image"],
            verified_incumbent=None if incumbent is None else incumbent["config_id"],
        )
        self.release_io, self.lock_owner = release_io, None
        self.names, self.services, self.gateway_name = NAMES, SERVICES, GATEWAY
        self.current = plan["current_image"] if plan.get("operation") in ("contract-091092", SFH_RECEIPT_UPDATE) else CURRENT
        self.recovery = plan["recovery_image"]
        self.source, self.recovery_source = tuple(plan["source"]), tuple(plan["recovery_source"])
        self.plan, self.gate_path, self.gate_sha = plan, gate_path, gate_sha
        self.old, self.commands, self.hashes = {}, {}, {}
        self.root = Path(plan["receipt_directory"])
        self.candidate = plan["candidate_image"]
        if release_io is not None:
            release_io.bind(self)

    def assert_locked(self):
        require(self.lock_owner is not None, "Single production lock owner missing")
        self.lock_owner.assert_owned()

    def switch_transaction(self):
        self.assert_locked()
        transaction(self)

    def final_readback(self, reverse):
        self.assert_locked()
        require(self.release_io is not None, "Accepted final readback adapter missing")
        self.release_io.final_readback(self.lock_owner, reverse)

    def verify_applied_sfh_schema(self):
        self.assert_locked()
        metadata = self.release_io.contract_schema_metadata(self.lock_owner)
        require(fingerprint(metadata["ledger"]) == "3a80cefeccc987c9a3384d3879b3bd1da4b6a6a9d22b1c61f59894cd0c015f7e"
                and metadata["journal"] is not None, "Required 077/092 contract schema changed")

    def run(self, args, timeout=180):
        self.assert_locked()
        deadline = datetime.fromisoformat(self.plan["transaction_deadline"].replace("Z", "+00:00"))
        require(
            deadline.tzinfo is not None
            and (deadline - datetime.now(UTC)).total_seconds() > timeout,
            "Command cannot finish before independent-backup deadline",
        )
        mutation = args[:2] in (["docker", "start"], ["docker", "stop"]) or (
            "compose" in args and "up" in args
        ) or (args[:3] == ["docker", "exec", "-e"] and args[-2:] == ["kong", "reload"])
        if "compose" in args and "up" in args:
            self.replacement_started = True
        # Never emit captured output or exception command: env/config may be secret.
        try:
            p = subprocess.Popen(
                args, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT if args[:2] == ["docker", "logs"] else subprocess.PIPE,
                start_new_session=True
            )
        except BaseException:
            raise UncertainCommandOutcome(
                "Command launch state unproven; manual readback required"
            ) from None
        try:
            stdout, _ = p.communicate(timeout=timeout)
        except BaseException:
            # Kill/reap the CLI and Compose plugin group, not just the CLI.
            # The daemon may still finish an accepted request. Never infer its
            # cancellation or immediately submit an opposite mutation.
            try:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    p.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    p.communicate(timeout=2)
            except BaseException:
                raise UncertainCommandOutcome(
                    "Command group termination unproven; manual readback required"
                ) from None
            raise UncertainCommandOutcome(
                "Daemon state requires manual terminal-state readback"
            ) from None
        if p.returncode and mutation:
            raise UncertainCommandOutcome("Mutation failed with potentially partial daemon state")
        require(p.returncode == 0, "Read-only command failed; inspect sanitized state")
        return stdout

    def uncertain_readback(self):
        """Retain the owner during bounded read-only observations, never auto-resume.

        A snapshot is not proof that a daemon request is terminal. The durable
        marker prohibits retry until the coordinator has reconciled that state.
        """
        self.assert_locked()
        observed = {
            "terminal_state_proven": False,
            "automatic_retry_allowed": False,
            "containers": {},
        }
        for name in (*self.names, self.gateway_name):
            try:
                value = json.loads(self.run(["docker", "inspect", name], timeout=10))[0]
                observed["containers"][name] = {
                    "id": value["Id"],
                    "image": value["Image"],
                    "running": value["State"]["Running"],
                    "status": value["State"].get("Status"),
                }
            except BaseException:
                observed["containers"][name] = {"observation_failed": True}
        if (self.root / "kong-drain-intent.json").is_file():
            try:
                gateway = json.loads(self.run(["docker", "inspect", self.gateway["Id"]], timeout=5))[0]
                observed["kong_admission"] = {
                    "worker_states": [[pid, start, retiring] for (pid, start), retiring
                                      in self.kong_workers(gateway["Id"]).items()],
                    "business_health_http": self.kong_proxy_status(gateway, "health"),
                    "proxy_hash": self.run(["docker", "exec", gateway["Id"], "sha256sum",
                                            "/usr/local/kong/nginx-kong.conf"], timeout=5).decode().split()[0],
                }
            except Exception:
                observed["kong_admission"] = {"observation_failed": True}
        path = self.root / "uncertain-readback.json"
        with path.open("w", encoding="utf-8") as f:
            json.dump(observed, f)
            f.flush()
            os.fsync(f.fileno())

    def inspect(self, name):
        return json.loads(self.run(["docker", "inspect", name]))[0]

    def hook(self, name):
        # Hooks are reviewed read-only drain/smoke probes, no shell or inline code.
        item = self.plan["probes"][name]
        path = Path(item["path"])
        require(digest(path.read_bytes()) == item["sha256"], "Probe drift")
        require(self.run(["python3", "-B", str(path)]).strip() == b"PASS", "Probe failed")

    def gate(self):
        self.assert_locked()
        if self.release_io is not None:
            return self.release_io.current_gate(self.lock_owner)
        result = load_production_deploy_gate(
            Path(self.gate_path),
            expected_sha256=self.gate_sha,
            expected_current_image_ids=self.inventory["current"],
            expected_rollback_image_ids=self.inventory["rollback"],
            expected_retained_image_ids=self.inventory.get("retained", []),
            retained_approval_path=(
                Path(self.plan["retained_approval_path"])
                if self.inventory.get("retained")
                else None
            ),
            expected_retained_approval_sha256=self.plan.get("retained_approval_file_sha256", ""),
            expected_candidate_image_ids=[self.candidate],
            expected_operation="deployment",
            required_service_images=self.inventory["service_images"],
            required_rollback_service_images=self.inventory["rollback_service_images"],
            expected_backup_target_sha256=self.plan["backup_target_sha256"],
        )
        captured = datetime.fromisoformat(result["captured_at"])
        require(captured >= self.lock_owner.acquired_at, "Gate evidence predates lock acquisition")
        require(
            all(
                self.inventory["service_images"].get(s) == self.current
                and self.inventory["rollback_service_images"].get(s) == self.recovery
                for s in self.names
            ),
            "Managed service role binding mismatch",
        )
        return result

    def preflight(self):
        gate = self.gate()
        capacity_path = self.plan.get("io", {}).get("paths", {}).get("root", "/home/ubuntu")
        st = os.statvfs(capacity_path)
        free = st.f_bavail * st.f_frsize
        require(
            free - gate["projected_deploy_bytes"] >= 12 * 1024**3, "Live free-space gate failed"
        )
        usage = int(
            self.run(["df", "--output=pcent", capacity_path])
            .decode()
            .splitlines()[-1]
            .strip()
            .rstrip("%")
        )
        require(0 <= usage <= 100, "Live usage evidence invalid")
        require(not self.root.exists(), "Existing attempt: read state before retry")
        self.validate_receipt_path()
        image = json.loads(self.run(["docker", "image", "inspect", self.candidate]))[0]
        require(
            image["Id"] == self.candidate
            and image["Architecture"] == "amd64"
            and image["Os"] == "linux",
            "Candidate image mismatch",
        )
        require(
            tuple(image["Config"]["Labels"].get(k) for k in LABEL_KEYS) == self.source,
            "Image source labels mismatch",
        )
        require(
            tuple(environment(image["Config"]).get(k) for k in ENV_KEYS) == self.source,
            "Image source ENV mismatch",
        )
        for image_id in set(self.inventory["current"]) | set(self.inventory["rollback"]):
            require(
                json.loads(self.run(["docker", "image", "inspect", image_id]))[0]["Id"] == image_id,
                "Protected image absent",
            )
        old_image = json.loads(self.run(["docker", "image", "inspect", self.current]))[0]
        require(
            runtime({"Config": image["Config"], "HostConfig": {}}, True)
            == runtime({"Config": old_image["Config"], "HostConfig": {}}, True),
            "Image runtime defaults changed outside provenance scope",
        )
        recovery = json.loads(self.run(["docker", "image", "inspect", self.recovery]))[0]
        require(
            recovery["Id"] == self.recovery
            and recovery["Architecture"] == "amd64"
            and recovery["Os"] == "linux",
            "Recovery image mismatch",
        )
        require(
            target_runtime({"Config": recovery["Config"], "HostConfig": {}}, True, self.plan)
            == runtime({"Config": old_image["Config"], "HostConfig": {}}, True),
            "Recovery runtime defaults changed outside approved metadata",
        )
        for name, service in zip(self.names, self.services, strict=False):
            d = self.inspect(name)
            require(d["Image"] == self.current and d["State"]["Running"], "Current service drift")
            require(
                fingerprint({"config": d["Config"], "host": d["HostConfig"]})
                == self.plan["runtime_sha256"][name],
                "Runtime approval drift",
            )
            self.old[name] = d
            labels = d["Config"]["Labels"]
            require(labels["com.docker.compose.service"] == service, "Service identity mismatch")
            cmd = [
                "docker",
                "compose",
                "--project-directory",
                labels["com.docker.compose.project.working_dir"],
                "-p",
                labels["com.docker.compose.project"],
            ]
            for filename in labels["com.docker.compose.project.config_files"].split(","):
                self.hashes[filename] = digest(Path(filename).read_bytes())
                cmd += ["-f", filename]
            self.commands[name] = cmd
            config = json.loads(self.run(cmd + ["config", "--format", "json"]))
            require(
                fingerprint(config) == self.plan["compose_sha256"][name], "Compose approval drift"
            )
            effective = config["services"][service]
            actual = environment(d["Config"])
            if self.plan.get("operation") == SFH_RECEIPT_UPDATE:
                modes = {"BUSINESS_PROJECT_PUBLICATION_MODE": "deferred_v1",
                         "BUSINESS_SCALAR_EDIT_MODE": "atomic_v1", "BUSINESS_SOURCE_FLOW_DELTAS": "1"}
                require(all(actual.get(k) == effective.get("environment", {}).get(k) == v
                            for k, v in modes.items()), "Incumbent publication configuration drift")
            require(
                all(actual.get(k) == str(v) for k, v in effective.get("environment", {}).items()),
                "Existing environment drift",
            )
        self.gateway = self.inspect(self.gateway_name)
        require(self.gateway["State"]["Running"], "Gateway not running")
        require(
            fingerprint({"config": self.gateway["Config"], "host": self.gateway["HostConfig"]})
            == self.plan["runtime_sha256"][self.gateway_name],
            "Gateway configuration drift",
        )
        require(self.hashes == self.plan["file_sha256"], "Compose file approval drift")
        for name in ("drained", "internal", "external"):
            probe = self.plan["probes"][name]
            require(
                digest(Path(probe["path"]).read_bytes()) == probe["sha256"], "Probe hash mismatch"
            )
        self.hook("internal")

    def validate_receipt_path(self):
        require(
            self.root.parent == Path("/home/ubuntu")
            and self.root.name.startswith("costflow-2426-"),
            "Invalid production receipt directory",
        )

    def overrides(self, reverse):
        source = self.recovery_source if reverse else self.source
        env = dict(zip(ENV_KEYS, source, strict=True))
        if not reverse:
            env.update(publication_environment(self.plan))
        return {
            s: {
                "image": self.recovery if reverse else self.candidate,
                "pull_policy": "never",
                "environment": env.copy(),
            }
            for s in self.services
        }

    def drained_readback(self):
        self.assert_locked()
        require(self.release_io is not None, "Missing drained-state collector")
        self.release_io.drained_readback(self.lock_owner)

    @staticmethod
    def verify_original_bindings(actual, original):
        # Docker may clear live IP/MAC/endpoint fields when a container stops.
        # Network membership, network ID, static IPAM and aliases must not drift.
        network_fields = ("NetworkID", "Aliases", "Links", "IPAMConfig", "DriverOpts", "GwPriority")
        def networks(row):
            return {
                name: {field: endpoint.get(field) for field in network_fields}
                for name, endpoint in row["NetworkSettings"]["Networks"].items()
            }

        require(
            isinstance(actual["Mounts"], list) and isinstance(original["Mounts"], list)
            and actual["Id"] == original["Id"] and actual["Image"] == original["Image"]
            and actual["Config"] == original["Config"]
            and actual["HostConfig"] == original["HostConfig"]
            and sorted(map(fingerprint, actual["Mounts"])) == sorted(map(fingerprint, original["Mounts"]))
            and networks(actual) == networks(original),
            "Original container changed during drain",
        )

    def resume_original(self, *, exact_original=False):
        # No image replacement has started. Do not recreate or select the bridge.
        self.assert_locked()
        if not exact_original:
            for name in reversed(self.names):
                actual = self.inspect(name)
                require(
                    actual["Id"] == self.old[name]["Id"]
                    and actual["Image"] == self.current
                    and runtime(actual) == runtime(self.old[name]),
                    "Original container changed during drain",
                )
                if not actual["State"]["Running"]:
                    self.run(["docker", "start", name])
                require(self.inspect(name)["State"]["Running"], "Original service failed to resume")
            self.restore_gateway()
            self.hook("internal")
            self.hook("external")
            return
        originals = {**self.old, self.gateway_name: self.gateway}
        snapshots = {}
        for name in (*self.names, self.gateway_name):
            actual = self.inspect(name)
            self.verify_original_bindings(actual, originals[name])
            snapshots[name] = actual
        gateway = snapshots[self.gateway_name]
        if not gateway["State"]["Running"]:
            self.run(["docker", "start", gateway["Id"]])
            started = self.inspect(self.gateway_name)
            self.verify_original_bindings(started, self.gateway)
            require(started["State"]["Running"] and
                    {k: v["IPAddress"] for k, v in started["NetworkSettings"]["Networks"].items()}
                    == {k: v["IPAddress"] for k, v in self.gateway["NetworkSettings"]["Networks"].items()},
                    "Original gateway did not reclaim its address before service startup")
        # Verify all originals before the first start; pin each command to its
        # exact container ID rather than a name that could have been replaced.
        for name in reversed(self.names):
            original = snapshots[name]
            if not original["State"]["Running"]:
                self.run(["docker", "start", original["Id"]])
            actual = self.inspect(name)
            require(actual["Id"] == original["Id"] and actual["State"]["Running"],
                    "Original service failed to resume")
        self.restore_kong_proxy(gateway["Id"], restarted=not gateway["State"]["Running"])
        self.hook("internal")
        self.hook("external")

    def drift(self):
        for path, expected in self.hashes.items():
            require(digest(Path(path).read_bytes()) == expected, "Compose file changed")
        # Only explicitly approved, already authorized dependencies. Do not
        # discover/read new .env or credential paths as an extra prerequisite.
        for path, expected in self.plan.get("io", {}).get("config_dependency_sha256", {}).items():
            require(
                digest(Path(path).read_bytes()) == expected,
                "Approved configuration dependency changed",
            )
        for name, command in self.commands.items():
            resolved = json.loads(self.run(command + ["config", "--format", "json"]))
            require(
                fingerprint(resolved) == self.plan["compose_sha256"][name],
                "Approved effective Compose changed",
            )
        for path, expected in getattr(self, "override_hashes", {}).items():
            require(digest(Path(path).read_bytes()) == expected, "Prepared override changed")

    def prepare(self):
        self.assert_locked()
        self.gate()
        self.drift()
        require(
            all(self.inspect(n)["Id"] == self.old[n]["Id"] for n in self.names),
            "Container replaced concurrently",
        )
        require(
            all(
                fingerprint(
                    {"config": self.inspect(n)["Config"], "host": self.inspect(n)["HostConfig"]}
                )
                == self.plan["runtime_sha256"][n]
                for n in (*self.names, self.gateway_name)
            ),
            "Runtime changed under lock",
        )
        self.root.mkdir(mode=0o700)
        self.override_hashes = {}
        for reverse in (False, True):
            services = self.overrides(reverse)
            path = self.root / ("rollback.json" if reverse else "candidate.json")
            with path.open("x", encoding="utf-8") as f:
                os.chmod(path, 0o600)
                json.dump({"services": services}, f)
            self.override_hashes[str(path)] = digest(path.read_bytes())
            for name, _service in zip(self.names, self.services, strict=False):
                before = json.loads(self.run(self.commands[name] + ["config", "--format", "json"]))
                require(
                    fingerprint(before) == self.plan["compose_sha256"][name],
                    "Base Compose changed since approval",
                )
                after = json.loads(
                    self.run(self.commands[name] + ["-f", str(path), "config", "--format", "json"])
                )
                expected = json.loads(json.dumps(before))
                # The override names both services, possibly across different chains.
                for key, changes in services.items():
                    require(key in expected["services"], "Missing managed Compose service")
                    target = expected["services"][key]
                    target["image"] = changes["image"]
                    target["pull_policy"] = "never"
                    target.setdefault("environment", {}).update(changes["environment"])
                require(after == expected, "Unapproved resolved Compose difference")
        self.record("prepared")

    def record(self, status):
        self.assert_locked()
        # Receipt contains no configurations, credentials or subprocess outputs.
        path = self.root / "state.json"
        with path.open("w", encoding="utf-8") as f:
            os.chmod(path, 0o600)
            json.dump(
                {
                    "status": status,
                    "current": self.current,
                    "candidate": self.candidate,
                    "source": self.source,
                    "recovery": self.recovery,
                    "recovery_source": self.recovery_source,
                    "time": time.time(),
                },
                f,
            )
            f.flush()
            os.fsync(f.fileno())

    def stop(self, name, seconds):
        d = self.inspect(name)
        if d["State"]["Running"]:
            self.run(["docker", "stop", "--time", str(seconds), name])
        d = self.inspect(name)
        require(
            not d["State"]["Running"] and d["State"]["ExitCode"] != 137, "Graceful drain failed"
        )

    def kong_workers(self, gateway_id):
        listing = self.run(["docker", "top", gateway_id, "-eo", "pid,lstart,args"], timeout=10)
        workers = {}
        for line in listing.decode("ascii", errors="strict").splitlines():
            match = re.fullmatch(
                r"\s*(\d+)\s+(.+?)\s+nginx: worker process( is shutting down)?\s*", line
            )
            if match:
                workers[(int(match[1]), match[2])] = bool(match[3])
        return workers

    def reload_kong_proxy(self, gateway_id, value):
        self.assert_locked()
        require(value in ("", "503") and gateway_id == self.gateway["Id"],
                "Unexpected Kong admission change")
        self.run(["docker", "exec", "-e", "KONG_NGINX_PROXY_RETURN=" + value,
                  gateway_id, "kong", "reload"], timeout=30)

    def kong_namespace_pid(self, host_pid):
        status = Path(f"/proc/{host_pid}/status").read_text(encoding="ascii")
        ids = re.search(r"^NSpid:\s*([\d\t ]+)$", status, re.MULTILINE)
        require(ids and int(ids[1].split()[0]) == host_pid, "Kong worker PID namespace changed")
        return int(ids[1].split()[-1])

    def kong_proxy_status(self, gateway, path):
        require(path in ("health", "events") and gateway["State"]["Running"], "Kong probe target changed")
        return self.run(["nsenter", "-t", str(gateway["State"]["Pid"]), "-n", "curl", "--noproxy", "*",
                         "--silent", "--max-time", "2", "--output", "/dev/null", "--write-out", "%{http_code}",
                         "http://127.0.0.1:8000/business-api/" + path], timeout=5).decode("ascii")

    def fence_kong(self):
        """Retire the accepting workers. Requests they already own may finish."""
        self.assert_locked()
        gateway_id = self.gateway["Id"]
        current = self.inspect(gateway_id)
        self.verify_original_bindings(current, self.gateway)
        require(current["State"]["Running"]
                and self.run(["docker", "exec", gateway_id, "kong", "version"], timeout=10).strip() == b"3.9.1"
                and not environment(current["Config"]).get("KONG_NGINX_PROXY_RETURN"),
                "Unsupported incumbent Kong admission configuration")
        workers = self.kong_workers(gateway_id)
        require(workers and not any(workers.values()), "Kong worker transition already in progress")
        self.kong_worker_pids = {self.kong_namespace_pid(pid) for pid, _ in workers}
        self.kong_reload_at = datetime.now(UTC).isoformat()
        self.kong_proxy_before = self.run(
            ["docker", "exec", gateway_id, "sha256sum", "/usr/local/kong/nginx-kong.conf"], timeout=10
        )
        with (self.root / "kong-drain-intent.json").open("x", encoding="ascii") as handle:
            json.dump({"container": gateway_id, "image": current["Image"],
                       "proxy_sha256": self.kong_proxy_before.decode().split()[0],
                       "workers": sorted(workers), "namespace_pids": sorted(self.kong_worker_pids),
                       "reload_at": self.kong_reload_at, "restore_override": ""}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        directory = os.open(self.root, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        self.reload_kong_proxy(gateway_id, "503")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            active = self.kong_workers(gateway_id)
            if (any(key not in workers and not retiring for key, retiring in active.items())
                    and all(active.get(key, True) for key in workers)):
                for path in ("health", "events"):
                    require(self.kong_proxy_status(current, path) == "503",
                            "Kong data plane did not refuse a new request")
                return workers
            time.sleep(0.25)
        raise RuntimeError("Kong did not retire its original accepting workers")

    def restore_kong_proxy(self, gateway_id, *, restarted=False):
        original = getattr(self, "kong_proxy_before", None)
        if original is None:
            if "pristine_resume" not in self.plan and self.plan.get("operation") != SFH_RECEIPT_UPDATE:
                return
            intent_path = self.root / "kong-drain-intent.json"
            if not intent_path.exists():
                return
            intent = json.loads(intent_path.read_text(encoding="ascii"))
            require(intent["container"] == gateway_id and intent["image"] == self.gateway["Image"]
                    and intent["restore_override"] == "" and re.fullmatch("[0-9a-f]{64}", intent["proxy_sha256"]),
                    "Kong restore intent does not match the original gateway")
            original = (intent["proxy_sha256"] + "  /usr/local/kong/nginx-kong.conf\n").encode()
        command = ["docker", "exec", gateway_id, "sha256sum", "/usr/local/kong/nginx-kong.conf"]
        if restarted:
            # A fresh master loads the original container environment. Verify it
            # actually serves the original business route before considering HUP.
            until = time.monotonic() + 20
            while time.monotonic() < until:
                try:
                    current = self.inspect(gateway_id)
                    if (self.kong_workers(gateway_id) and self.run(command, timeout=5) == original
                            and self.kong_proxy_status(current, "health") == "200"):
                        return
                except UncertainCommandOutcome:
                    raise
                except RuntimeError:
                    pass
                time.sleep(0.25)
        # Reconcile the serving generation even if a previous HUP updated only
        # the config file. A successful external probe is still required.
        self.reload_kong_proxy(gateway_id, "")
        require(self.run(command, timeout=10) == original, "Original Kong proxy config did not return")

    def retiring_connections(self, ns, workers):
        """Return the old generation's TCP sockets, including non-established ones."""
        listing = self.run(ns + ["ss", "-Hntpe"], timeout=8).decode("ascii")
        result = {}
        for line in listing.splitlines():
            owners = {int(x) for x in re.findall(r"\bpid=(\d+)", line)}
            if not owners.intersection(workers):
                continue
            fields = line.split()
            cookie = re.search(r"\bsk:([0-9a-f]+)\b", line)
            require(len(owners) == 1 and len(fields) >= 5 and cookie,
                    "Cannot identify a retiring Kong socket")
            result[cookie[1]] = (owners.pop(), fields[0], fields[3], fields[4])
        return result

    def finish_kong_requests(self, workers):
        gateway = self.inspect(self.gateway["Id"])
        api = self.inspect(self.old[self.names[0]]["Id"])
        networks = gateway["NetworkSettings"]["Networks"].keys() & api["NetworkSettings"]["Networks"].keys()
        require(len(networks) == 1, "Ambiguous API to Kong network")
        network = next(iter(networks))
        proxy_ip, api_ip = (str(ipaddress.IPv4Address(row["NetworkSettings"]["Networks"][network]["IPAddress"]))
                            for row in (gateway, api))
        ns = ["nsenter", "-t", str(gateway["State"]["Pid"]), "-n"]
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            active = self.kong_workers(gateway["Id"])
            remaining = workers.keys() & active.keys()
            if not remaining:
                logs = self.run(["docker", "logs", "--since", self.kong_reload_at, gateway["Id"]], timeout=10)
                for pid in self.kong_worker_pids:
                    require(re.search(rb"worker process " + str(pid).encode() + rb" exited with code 0\b", logs),
                            "Original Kong worker lacks a normal exit receipt")
                return
            require(all(active[key] for key in remaining), "Original Kong worker is accepting requests")
            pids = {pid for pid, _ in remaining}
            sockets = self.retiring_connections(ns, pids)
            upstream = [s for s in sockets.values() if s[3] == f"{api_ip}:8080"]
            clients = [s for s in sockets.values() if s[2] == f"{proxy_ip}:8000"]
            # This legacy gateway has plain HTTP/1.1 on its frontend proxy hop.
            # Only a single remaining request is eligible. Other requests keep
            # their transports and can finish or trigger an ordinary restore.
            if (len(sockets) != 2 or len(upstream) != 1 or len(clients) != 1
                    or upstream[0][0] != clients[0][0] or len(remaining) != 1
                    or any(s[1] != "ESTAB" for s in sockets.values())):
                time.sleep(0.5)
                continue
            port = int(upstream[0][2].rsplit(":", 1)[1])
            require(upstream[0][2] == f"{proxy_ip}:{port}", "Unexpected Kong upstream endpoint")
            if not self.confirm_event_stream(ns, api, proxy_ip, api_ip, port):
                continue
            if self.retiring_connections(ns, pids) != sockets:
                continue
            # A retiring worker does not pool finished upstream connections.
            # The new generation serves 503 locally and opens no upstreams.
            # The final socket selector must also bind the kernel identity.
            self.end_confirmed_subscription(ns, sockets, upstream[0])
        raise RuntimeError("Kong still owns an unclassified request; restore original admission")

    def confirm_event_stream(self, ns, api, gateway_ip, api_ip, port):
        # Only match the complete HTTP/1 chunk for the old API's heartbeat.
        # The kernel rejects all other packets. No request or body is printed.
        frame = b"d\r\n: heartbeat\n\n\r\n"
        terms = [f"ip and src host {api_ip} and dst host {gateway_ip}",
                 f"tcp src port 8080 and tcp dst port {port}",
                 "ip[2:2]-((ip[0]&15)<<2)-((tcp[12]&240)>>2)=18"]
        for offset in range(0, len(frame), 4):
            chunk = frame[offset:offset + 4]
            terms.append(f"tcp[((tcp[12]&240)>>2)+{offset}:{len(chunk)}]={int.from_bytes(chunk, 'big')}")
        # An ordinary slow write has no heartbeat. Allow it to finish and
        # resample instead of treating this observation timeout as a stop.
        command = ["sh", "-c",
                   'timeout 18 "$@"; rc=$?; case "$rc" in 0) echo witnessed;; 124) echo absent;; *) exit "$rc";; esac',
                   "event-heartbeat", "tcpdump", "-p", "-i", "any", "-nn", "-q", "-c", "1", " and ".join(terms)]
        witness = self.run(ns + command, timeout=21)
        if (not witness.rstrip().endswith(b"witnessed")
                or f"{api_ip}.8080 > {gateway_ip}.{port}:".encode() not in witness):
            return False
        # Stream the access log on the host. Only the last response for this
        # precise transport is retained; no historical requests leave the filter.
        route_check = """
import re, subprocess, sys
api, since, peer = sys.argv[1:]
pattern = rb'(?<![0-9.])' + re.escape(peer.encode()) + rb' - "([^"]+) HTTP/1[.]1" ([0-9]+)'
last = False
with subprocess.Popen(['docker','logs','--since',since,api], stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT) as logs:
    for line in logs.stdout:
        match = re.search(pattern, line)
        if match:
            last = match[2] == b'200' and match[1].partition(b'?')[0] == b'GET /events'
    if logs.wait() != 0:
        raise SystemExit(1)
print('events' if last else 'unclassified')
"""
        return self.run(["python3", "-I", "-c", route_check, api["Id"], api["State"]["StartedAt"],
                         f"{gateway_ip}:{port}"], timeout=15).strip() == b"events"

    def end_confirmed_subscription(self, ns, sockets, upstream):
        self.assert_locked()
        cookie, = (key for key, value in sockets.items() if value == upstream)
        local, remote = upstream[2], upstream[3]
        require(remote.endswith(":8080") and int(cookie, 16) not in (0, 2**64 - 1),
                "Confirmed notification socket lacks an exact kernel identity")
        # ss -K binds its own fresh lookup, not the cookie we just witnessed.
        # The kernel compares both tuple and cookie; a reused port must survive.
        close_stream = """
import errno, socket, struct, sys
local, remote, identity = sys.argv[1:]
source, sport = local.split(':')
target, dport = remote.split(':')
cookie = int(identity, 16)
sockid = (struct.pack('!HH', int(sport), int(dport))
          + socket.inet_aton(source).ljust(16, b'\\0')
          + socket.inet_aton(target).ljust(16, b'\\0')
          + struct.pack('=III', 0, cookie & 0xffffffff, cookie >> 32))
req = struct.pack('=BBBBI', socket.AF_INET, socket.IPPROTO_TCP, 0, 0, 2) + sockid
with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 4) as diag:
    diag.settimeout(2)
    diag.sendto(struct.pack('=IHHII', 16 + len(req), 21, 5, 1, 0) + req, (0, 0))
    data, sender = diag.recvfrom(4096)
    length, kind, _, seq, _ = struct.unpack_from('=IHHII', data)
    if not (sender[0] == 0 and kind == 2 and seq == 1 and 20 <= length <= len(data)):
        raise RuntimeError('Unconfirmed kernel response')
    error, = struct.unpack_from('=i', data, 16)
    print('finished' if error in (0, -errno.ENOENT, -errno.ESTALE) else 'errno=' + str(-error))
"""
        outcome = self.run(ns + ["python3", "-I", "-c", close_stream, local, remote, cookie], timeout=6).strip()
        require(outcome == b"finished", "Kernel declined notification retirement: " + outcome.decode("ascii")[:16])

    def wait_for_api_database_work(self):
        """A disconnected manifest request can still own work on the old API's read pool."""
        self.assert_locked()
        api = self.inspect(self.old[self.names[0]]["Id"])
        database = self.inspect(self.release_io.cfg["database"]["container"])
        networks = api["NetworkSettings"]["Networks"].keys() & database["NetworkSettings"]["Networks"].keys()
        require(len(networks) == 1 and api["State"]["Running"], "Ambiguous incumbent API database route")
        network = next(iter(networks))
        address = ipaddress.IPv4Address(api["NetworkSettings"]["Networks"][network]["IPAddress"])
        # Count every non-idle client transaction from this API, including writes and idle-in-transaction.
        # pg_stat_activity truncates query text here. No statement or backend is cancelled.
        query = ("select count(*) from pg_stat_activity where backend_type='client backend' "
                 f"and client_addr=inet '{address}' and state is distinct from 'idle'")
        command = self.release_io.backup._psql() + ["-c", query]
        recovery = self.plan["phase_budget"]["before_switch"]["remaining_worst_case_seconds"]
        deadline = datetime.fromisoformat(self.plan["transaction_deadline"].replace("Z", "+00:00"))
        available = (deadline - datetime.now(UTC)).total_seconds() - recovery
        end = time.monotonic() + min(self.release_io.backup.timeout, available)
        quiet = 0
        previous = None
        while time.monotonic() + 5 < end:
            value = self.run(command, timeout=5).strip()
            require(value.isdigit(), "Incumbent API database activity readback failed")
            count = int(value)
            if count != previous:
                print(f"Incumbent API non-idle database sessions: {count}", flush=True)
                previous = count
            quiet = quiet + 1 if count == 0 else 0
            if quiet >= 2:
                return
            time.sleep(1)
        raise RuntimeError("Incumbent API database work did not drain within its release window")

    def drain(self):
        if "pristine_resume" in self.plan or self.plan.get("operation") == SFH_RECEIPT_UPDATE:
            workers = self.fence_kong()
            self.finish_kong_requests(workers)
            if self.plan.get("candidate_image") == SFH_CHOICES_CANDIDATE:
                self.wait_for_api_database_work()
        self.stop(self.gateway_name, 30)
        self.stop(self.names[0], 60)
        self.hook("drained")
        self.stop(self.names[1], 120)
        self.hook("drained")

    def recover_ingress(self):
        # Inspect first after uncertain command; do not replay the failed command.
        self.stop(self.gateway_name, 30)
        self.stop(self.names[0], 60)
        self.stop(self.names[1], 120)

    def replace(self, reverse):
        receipt_update = self.plan.get("operation") == SFH_RECEIPT_UPDATE
        require(not (receipt_update and reverse), "Exposed SFH update requires reconciled recovery")
        if reverse and verified_incumbent_binding(self.plan) is not None:
            self.contract_schema_phase.progress.assert_automatic_recovery_safe(receipt_directory=self.root)
        self.drift()
        override = str(self.root / ("rollback.json" if reverse else "candidate.json"))
        contract_forward = self.plan.get("operation") == "contract-091092" and not reverse
        roles = list(zip(self.names, self.services, strict=False))
        for index, (name, service) in enumerate(roles if contract_forward or receipt_update else reversed(roles)):
            if receipt_update and index == 1:
                self.hook("contract_api_ready")
            if contract_forward and index == 1:
                # Only the new API is running here; gateway and old worker stay
                # drained until current-edit-safe business transition completes.
                self.hook("contract_api_ready")
                if not self.plan.get("contract_release_only", False):
                    try:
                        self.release_io.finish_contract_business_transition(self.lock_owner)
                    except BaseException as exc:
                        # Business replacement may have committed. Do not retry it
                        # or restore old workers after a lost business response.
                        raise UncertainCommandOutcome("Business transition requires readback") from exc
                admission = self.contract_schema_phase.admission
                if admission is not None:
                    admission.guard(self.release_io, self.lock_owner)
                else:
                    require(self.plan.get("contract_release_only") is True
                            and self.plan["io"]["scope"] == "isolated-rehearsal"
                            and self.plan.get("target_kind") == "isolated-local-rehearsal",
                            "Only explicitly isolated release-only may lack production admission")
                    self.release_io.guard(self.lock_owner)
            self.drift()
            self.run(
                self.commands[name]
                + [
                    "-f",
                    override,
                    "up",
                    "-d",
                    "--no-deps",
                    "--no-build",
                    "--pull",
                    "never",
                    "--force-recreate",
                    service,
                ]
            )

    def verify(self, reverse):
        expected = self.recovery if reverse else self.candidate
        for name in self.names:
            d = self.inspect(name)
            require(
                d["Image"] == expected and d["State"]["Running"], "Service image/state mismatch"
            )
            expected_runtime = runtime(self.old[name], True)
            if not reverse:
                expected_runtime["config"]["Env"].update(publication_environment(self.plan))
            require(
                target_runtime(d, reverse, self.plan) == expected_runtime,
                "Runtime configuration changed",
            )
            require(
                sorted(d.get("Mounts", []), key=lambda m: m["Destination"])
                == sorted(self.old[name].get("Mounts", []), key=lambda m: m["Destination"]),
                "Mount drift",
            )
            if not reverse:
                require(
                    tuple(environment(d["Config"]).get(k) for k in ENV_KEYS) == self.source,
                    "Container provenance mismatch",
                )
        self.hook("internal")

    def restore_gateway(self, *, exact_original=False):
        desired = self.gateway["NetworkSettings"]["Networks"]
        current = self.inspect(self.gateway_name)
        require(current["Id"] == self.gateway["Id"], "Gateway replaced unexpectedly")
        if exact_original:
            self.verify_original_bindings(current, self.gateway)
        api = self.inspect(self.names[0])
        if exact_original:
            self.verify_original_bindings(api, self.old[self.names[0]])
        overlap = any(
            v.get("IPAddress") and v["IPAddress"] == desired.get(k, {}).get("IPAddress")
            for k, v in api["NetworkSettings"]["Networks"].items()
        )
        if overlap:
            self.stop((api["Id"] if exact_original else self.names[0]), 60)
        if not current["State"]["Running"]:
            self.run(["docker", "start", (current["Id"] if exact_original else self.gateway_name)])
        if overlap:
            self.run(["docker", "start", (api["Id"] if exact_original else self.names[0])])
        self.restore_kong_proxy(current["Id"], restarted=not current["State"]["Running"])
        actual = self.inspect(self.gateway_name)
        require(actual["State"]["Running"] and (not exact_original or actual["Id"] == current["Id"]),
                "Gateway restoration failed")
        require(
            {k: v["IPAddress"] for k, v in actual["NetworkSettings"]["Networks"].items()}
            == {k: v["IPAddress"] for k, v in desired.items()},
            "Gateway address changed",
        )

    def smoke(self, reverse=False):
        self.hook("external")


def validate_production_plan(plan):
    """Fixed production lane only; this never admits the isolated fixture path."""
    validate_bindings(plan)
    require(
        (plan.get("operation") in ("deployment", SFH_RECEIPT_UPDATE) and plan.get("migration_free") is True)
        or (plan.get("operation") == "contract-091092" and plan.get("migration_free") is False),
        "Only the reviewed migration-free deployment operation is supported",
    )
    cfg = plan["io"]
    require(
        cfg.get("scope") == "production"
        and cfg.get("engine_mode") == "classic"
        and tuple(cfg.get("managed_names", ())) == NAMES
        and tuple(cfg.get("managed_services", ())) == SERVICES
        and cfg.get("gateway_name") == GATEWAY
        and cfg.get("docker_executable", "docker") == "docker"
        and cfg.get("lock_path", LOCK_PATH) == LOCK_PATH,
        "Production target/engine/lock binding mismatch",
    )
    require(
        set(cfg["artifacts"]) == {"recovery", "candidate"}
        and all(not item.get("source_path") for item in cfg["artifacts"].values()),
        "Production requires the bounded two-archive input pipe, not target source copies",
    )
    incumbent = verified_incumbent_binding(plan)
    inventory = validate_inventory(
        plan.get("protected_inventory"), plan["candidate_image"], plan["recovery_image"],
        verified_incumbent=None if incumbent is None else incumbent["config_id"],
    )
    current = plan["current_image"] if plan.get("operation") in ("contract-091092", SFH_RECEIPT_UPDATE) else CURRENT
    require(
        all(
            inventory["service_images"].get(name) == current
            and inventory["rollback_service_images"].get(name) == plan["recovery_image"]
            for name in NAMES
        ),
        "Managed production current/rollback roles mismatch",
    )
    if incumbent is not None:
        require(
            {name for name, image in inventory["rollback_service_images"].items()
             if image == incumbent["config_id"]} == set(NAMES),
            "Only the two managed services may recreate the verified incumbent",
        )
    return inventory


def validate_entry_inputs(plan, evidence, plan_sha256):
    """Verify the coordinator-supplied review's existing plan/file bindings.

    Hash equality is not reviewer authentication or a grant of approval. The
    review's expected hash must be supplied from the independent review process;
    this function never generates or upgrades an acceptance record.
    """
    inventory = validate_production_plan(plan)
    require(
        evidence.get("kind") == "independently-reviewed-real-rehearsal"
        and evidence.get("plan_sha256") == plan_sha256
        and evidence.get("candidate_image") == plan["candidate_image"]
        and evidence.get("recovery_image") == plan["recovery_image"]
        and tuple(evidence.get("recovery_source", ())) == tuple(plan["recovery_source"])
        and evidence.get("result") == "passed"
        and evidence.get("evidence_files"),
        "Real rehearsal acceptance missing or mismatched",
    )
    expected_modules = OPERATIONAL_MODULES
    if plan.get("operation") == SFH_RECEIPT_UPDATE:
        expected_modules += ("contract_schema_metadata.py",)
    if plan.get("operation") == "contract-091092":
        from contract_production_admission import MODULES
        expected_modules += MODULES
    modules = evidence.get("operational_modules")
    require(
        isinstance(modules, dict) and set(modules) == set(expected_modules),
        "Review must bind all eight operational module files",
    )
    root = Path(__file__).resolve().parent
    for name in expected_modules:
        require(digest((root / name).read_bytes()) == modules[name], "Operational module drift")
    require(
        evidence.get("controller_sha256") == modules["image_only_controller.py"],
        "Controller review binding mismatch",
    )
    files = {}
    for entry in evidence["evidence_files"]:
        key = str(Path(entry["path"]))
        require(key not in files, "Duplicate reviewed evidence path")
        require(digest(Path(key).read_bytes()) == entry["sha256"], "Rehearsal artifact drift")
        files[key] = entry["sha256"]
    require(
        {inventory["source_report_sha256"], inventory["review_sha256"]}
        | set(inventory["rollback_evidence"].values())
        <= set(files.values()),
        "Inventory source, role review or rollback proof is not a verified review file",
    )
    cfg = plan["io"]
    required = (
        "scope_review",
        "completion",
        "target",
        "configuration",
        "budget_assumptions",
        "secondary_backup",
    )
    refs = [cfg["evidence"][key] for key in required]
    if "pristine_resume" in plan:
        require(verified_incumbent_binding(plan) is not None,
                "Restored attempt requires the production release-only profile")
        ref = plan["pristine_resume"]
        previous = bound_json(ref["path"], ref["sha256"])
        refs.extend([ref, previous["old_plan"], previous["old_review"], previous["state"]])
        if plan.get("operation") == SFH_RECEIPT_UPDATE:
            refs.extend(previous["sfh_receipt_files"].values())
        if "manual_recovery" in previous:
            refs.append(previous["manual_recovery"])
    if plan.get("operation") == "contract-091092":
        refs.append(cfg["evidence"]["contract_qualification"])
        refs.extend(contract_admission(plan).qualification["transport_sources"].values())
    refs += [cfg["artifacts"][role]["descriptor"] for role in ("recovery", "candidate")]
    refs += [plan["probes"][name] for name in ("internal", "external", "drained")]
    if plan.get("operation") in ("contract-091092", SFH_RECEIPT_UPDATE):
        refs.append(plan["probes"]["contract_api_ready"])
    if plan.get("operation") == SFH_RECEIPT_UPDATE:
        refs.append(plan["probes"]["incumbent_api_ready"])
    if inventory.get("retained"):
        reference = {
            "path": plan["retained_approval_path"],
            "sha256": plan["retained_approval_file_sha256"],
        }
        refs.append(reference)
        require(
            bound_json(reference["path"], reference["sha256"]) == inventory["retained_approval"],
            "Embedded retained roles differ from the reviewed approval file",
        )
    require(
        all(files.get(str(Path(ref["path"]))) == ref["sha256"] for ref in refs),
        "Plan input is outside the independently reviewed evidence files",
    )


def build_production_backend(plan, *, contract_sessions=None, contract_business_transition=None):
    """Construction only: the adapter's commands still require the one lock owner."""
    validate_production_plan(plan)
    io = LocalReleaseIO(plan)
    if plan.get("operation") == "contract-091092":
        if contract_sessions is None:
            from contract_production_sessions import open_contract_sessions
            contract_sessions = open_contract_sessions
        require(callable(contract_sessions), "Exact existing maintenance/runtime session provider missing")
        io.contract_admission = contract_admission(plan)
        if not io.contract_admission.release_only:
            if contract_business_transition is None:
                from contract_transition_callback import make_owner_bound_transition
                contract_business_transition = make_owner_bound_transition(io)
            require(callable(contract_business_transition), "Current-edit-safe business transition adapter missing")
            io.contract_business_transition = contract_business_transition
        io.contract_admission.bind_transports(contract_sessions, contract_business_transition)
        io.contract_sessions = contract_sessions
    # No cached gate file is accepted by this entry. current_gate validates the
    # fresh observation made by this exact adapter under locked_release's owner.
    return DockerBackend(plan, None, None, release_io=io)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("plan", "plan-sha256", "rehearsal", "rehearsal-sha256"):
        p.add_argument("--" + key, required=True)
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    plan = bound_json(a.plan, a.plan_sha256)
    evidence = bound_json(a.rehearsal, a.rehearsal_sha256)
    validate_entry_inputs(plan, evidence, a.plan_sha256)
    if not a.apply:
        print("Bound inputs checked only; no production readiness claimed")
        return
    # Explicit apply follows the exact independent review and all input checks.
    # No cached gate or alternative operation can enter this path.
    locked_release(build_production_backend(plan))


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        # No traceback: errors from config/probe tools can contain secrets.
        print(
            "Controller stopped; inspect private state and sanitized readback. No success claimed."
        )
        raise SystemExit(1) from None
