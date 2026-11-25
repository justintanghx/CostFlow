"""Concrete target-local release I/O. Import-safe; entry requires reviewed inputs.

No SSH, upload, image pull/build, database write, cleanup or automatic approval.
All commands run synchronously in the lock owner's target-local environment.
"""

import hashlib
import json
import os
import re
import select
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from artifact_identity import chains, file_sha, inspect_archive, verify_engine_image
from backup_collector import BackupCollector, StreamRunner
from production_deploy_gate import validate_production_deploy_gate
from single_lock_release import (
    SFH_CHOICES_CANDIDATE,
    SFH_RECEIPT_UPDATE,
    fingerprint,
    require,
    verified_incumbent_binding,
)

UTC = timezone.utc  # noqa: UP017 -- production Python 3.10 has no datetime.UTC.


def canonical(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def docker_daemon_id(response):
    """Normalize only the daemon ID stream, preserving exact identity comparison."""
    if isinstance(response, bytes):
        try:
            response = response.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise RuntimeError("Docker daemon identity output is not valid UTF-8") from None
    require(isinstance(response, str), "Docker daemon identity output is not text")
    value = response.strip()
    require(bool(value), "Docker daemon identity output is empty")
    require(value.isascii() and value.isprintable() and not any(c.isspace() for c in value),
            "Docker daemon identity output is malformed")
    return value


def bound_document(reference):
    raw = Path(reference["path"]).read_bytes()
    require(
        hashlib.sha256(raw).hexdigest() == reference["sha256"],
        "Independent source document changed",
    )
    return json.loads(raw)


def stable_file(path):
    path = Path(path)
    before = path.stat(follow_symlinks=False)
    require(stat.S_ISREG(before.st_mode), "Evidence is not a regular file")
    result = file_sha(path)
    after = path.stat(follow_symlinks=False)
    require(
        (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns),
        "Evidence changed during read",
    )
    return result, after


def require_private_release_directory(path):
    info = path.lstat()
    require(path.is_absolute() and path.resolve() == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o700,
            "Previous release directory is not private and root-owned")


def ordered_target_mounts(observed, approved):
    """Docker's mount array order is not identity; preserve the approved encoding."""
    maps = []
    for rows in (observed, approved):
        require(isinstance(rows, list), "Invalid target mounts")
        require(
            all(
                isinstance(row, dict)
                and set(row) == {"source", "destination", "rw"}
                and isinstance(row["source"], str)
                and isinstance(row["destination"], str)
                and bool(row["source"])
                and bool(row["destination"])
                and type(row["rw"]) is bool
                for row in rows
            ),
            "Invalid target mount identity",
        )
        mapping = {row["destination"]: row for row in rows}
        require(len(mapping) == len(rows), "Duplicate target mount destination")
        maps.append(mapping)
    require(maps[0] == maps[1], "Actual target mount set or attributes changed")
    return [maps[0][row["destination"]] for row in approved]


class LocalReleaseIO:
    def __init__(
        self, plan, *, runner=None, backup=None, clock=lambda: datetime.now(UTC), input_stream=None
    ):
        self.plan, self.cfg, self.clock = plan, plan["io"], clock
        self.runner = runner or StreamRunner()
        self.input_stream = input_stream
        self.backup = backup or BackupCollector(self.cfg["database"])
        self.owner = self.backend = self.latest = None
        self.archives, self.loaded, self.baseline = {}, {}, None
        self.descriptors = {}
        self.refs = self.cfg["evidence"]
        self.scope = bound_document(self.refs["scope_review"])
        self.completion = bound_document(self.refs["completion"])
        self.target_binding = bound_document(self.refs["target"])
        self.config_binding = bound_document(self.refs["configuration"])
        self.assumptions = bound_document(self.refs["budget_assumptions"])
        require(
            self.scope["completion_sha256"] == self.refs["completion"]["sha256"]
            and self.scope["production_migration_change_found"] is False
            and self.scope["result"]
            == (
                "isolated_fixture_observed_not_production_evidence"
                if self.cfg.get("scope") == "isolated-rehearsal"
                else "bounded_recovery_evidence_verified_not_deployment_ready"
            ),
            "Missing independently reviewed image-only recovery scope",
        )
        reviewed = self.scope["actual_dump_and_live_equality"]
        require(
            reviewed["target_sha256"] == self.completion["target_sha256"]
            and reviewed["state_sha256"] == self.completion["selected_state_sha256"]
            and reviewed["backup_sha256"] == self.completion["backup"]["sha256"],
            "Independent review covers different target, state or dump",
        )
        require(
            canonical(self.target_binding["target"])
            == self.target_binding["target_sha256"]
            == self.completion["target_sha256"]
            == plan["backup_target_sha256"],
            "Target source chain mismatch",
        )
        self.spec = self.completion["selected_state_contract"]["spec"]
        require(
            canonical(self.spec) == self.completion["spec_sha256"]
            and self.scope["actual_dump_and_live_equality"]["spec_sha256"] == canonical(self.spec),
            "Selected projection scope changed",
        )
        require(
            self.completion["database_runtime_restore_verified"] is False
            and self.completion["deployment_approved"] is False,
            "Unexpected evidence authority",
        )
        self.deadline = datetime.fromisoformat(plan["transaction_deadline"].replace("Z", "+00:00"))
        require(self.deadline.tzinfo is not None, "Deadline timezone missing")
        if self.input_stream is None and self.cfg.get("scope") != "isolated-rehearsal":
            self.input_stream = BoundedInputPipe(self.deadline, clock=self.clock)

    def bind(self, backend):
        self.backend = backend

    def verify_restored_attempt(self, owner):
        """Verify the previous terminal under the same owner that will switch services."""
        self.guard(owner)
        proof = bound_document(self.plan["pristine_resume"])
        self.restored_containers = self.verify_previous_receipt(self.plan, proof, reconciled_allowed=True)
        if self.plan["operation"] == SFH_RECEIPT_UPDATE:
            gateway = self.restored_containers[self.cfg["gateway_name"]]["id"]
            intent = bound_document(proof["sfh_receipt_files"]["kong-drain-intent.json"])
            config_path = "/usr/local/kong/nginx-kong.conf"
            actual = self.docker("exec", gateway, "sha256sum", config_path).decode().split()
            require(actual == [intent["proxy_sha256"], config_path], "Original Kong proxy configuration changed")
            self.guard(owner)

    @classmethod
    def verify_previous_receipt(cls, plan, proof, *, reconciled_allowed):
        old = bound_document(proof["old_plan"])
        review = bound_document(proof["old_review"])
        state = bound_document(proof["state"])
        previous = Path(old["receipt_directory"])
        require_private_release_directory(previous)
        sfh = plan.get("operation") == SFH_RECEIPT_UPDATE
        require(
            verified_incumbent_binding(old) is not None
            and (old.get("operation") == SFH_RECEIPT_UPDATE and old["candidate_image"] == SFH_CHOICES_CANDIDATE
                 if sfh else old.get("contract_release_only") is True)
            and review["kind"] == "independently-reviewed-real-rehearsal"
            and review["result"] == "passed" and review["plan_sha256"] == proof["old_plan"]["sha256"]
            and Path(proof["state"]["path"]) == previous / "state.json"
            and stat.S_ISREG((previous / "state.json").lstat().st_mode)
            and plan["receipt_directory"] == str(previous) + "-resume"
            and (not reconciled_allowed or not os.path.lexists(plan["receipt_directory"])),
            "Previous receipt does not permit a pristine release-only continuation",
        )
        names = {"candidate.json", "rollback.json", "state.json"}
        if sfh:
            require("pristine_resume" not in old and "manual_recovery" not in proof
                    and old.get("migration_free") is plan.get("migration_free") is True
                    and all(k not in old and k not in plan for k in ("contract_release_only", "publication_environment")),
                    "Only the first automatically restored SFH image-only attempt may continue")
            files = proof["sfh_receipt_files"]
            require(set(files) == {"candidate.json", "rollback.json", "kong-drain-intent.json"},
                    "Incomplete original SFH receipt")
            names.add("kong-drain-intent.json")
            for filename, reference in files.items():
                path = previous / filename
                require(Path(reference["path"]) == path and stat.S_ISREG(path.lstat().st_mode)
                        and stable_file(path)[0] == reference["sha256"], "Original SFH receipt file changed")
        if "pristine_resume" in old:
            require(reconciled_allowed and state["status"] == "uncertain_operation_manual_readback_required",
                    "Unqualified repeat continuation")
            prior = cls.verify_previous_receipt(old, bound_document(old["pristine_resume"]), reconciled_allowed=False)
            require(prior == proof["original_containers"], "Reconciled originals differ from first attempt")
            manual = bound_document(proof["manual_recovery"])
            require(manual["status"] == "original_services_verified_after_manual_recovery"
                    and manual["plan_sha256"] == proof["old_plan"]["sha256"]
                    and manual["release_status"] == state["status"] and manual["internal"] == manual["external"] == "PASS"
                    and manual["contract_schema_absent"] is True and manual["highest"] == "090"
                    and manual["ledger_count"] == 75 and manual["ordinary_window_marker"] is False
                    and set(manual["containers"]) == set(prior)
                    and {n: {"id": row["id"], "image": row["image"]} for n, row in manual["containers"].items()
                         if row["status"] == "running"} == prior, "Manual original recovery is not proven")
            names.update(("uncertain-readback.json", "kong-drain-intent.json"))
            for name in ("state.json", "uncertain-readback.json", "kong-drain-intent.json"):
                require(stable_file(previous / name)[0] == manual["receipt_hashes"][name],
                        "Reconciled receipt differs from manual recovery")
            intent = bound_document({"path": str(previous / "kong-drain-intent.json"),
                                     "sha256": manual["receipt_hashes"]["kong-drain-intent.json"]})
            uncertain = bound_document({"path": str(previous / "uncertain-readback.json"),
                                        "sha256": manual["receipt_hashes"]["uncertain-readback.json"]})
            require(manual["original_gateway_config_sha256"] == intent["proxy_sha256"]
                    and intent["container"] == prior[old["io"]["gateway_name"]]["id"]
                    and set(uncertain["containers"]) == set(prior)
                    and {n: {"id": row["id"], "image": row["image"]} for n, row in uncertain["containers"].items()
                         if row["running"] is False and row["status"] == "exited"} == prior,
                    "Uncertain readback is not the fully stopped original set")
        else:
            require(state["status"] == "aborted_original_restored" and "manual_recovery" not in proof,
                    "Original attempt was not restored")
        require({f.name for f in previous.iterdir()} == names, "Unexpected previous release receipt contents")
        for key in ("operation", "source", "recovery_source", "current_image", "candidate_image",
                    "recovery_image", "artifact_sha256", "verified_incumbent_rollback",
                    "backup_target_sha256", "configuration_sha256", "protected_inventory"):
            require(old[key] == plan[key], "Restored release identities differ")
        if sfh:
            for key in ("compose_sha256", "runtime_sha256", "file_sha256"):
                require(old[key] == plan[key], "Restored SFH service configuration differs")
            for key in ("managed_services", "engine_mode", "config_dependency_paths", "config_dependency_sha256"):
                require(old["io"][key] == plan["io"][key], "Restored SFH runtime dependencies differ")
        else:
            require(old["publication_environment"] == plan["publication_environment"], "Restored release identities differ")
        for key in ("stage_directory", "daemon_id", "paths", "database", "managed_names", "gateway_name"):
            require(old["io"][key] == plan["io"][key], "Restored release target differs")
        for key, value in (("candidate", "candidate_image"), ("current", "current_image"),
                           ("recovery", "recovery_image"), ("source", "source"),
                           ("recovery_source", "recovery_source")):
            require(state[key] == plan[value], "Restored terminal image/source mismatch")
        require(proof["stage_directory"] == plan["io"]["stage_directory"], "Restored staging root differs")
        originals = proof["original_containers"]
        require(set(originals) == {*plan["io"]["managed_names"], plan["io"]["gateway_name"]},
                "Restored original container set differs")
        config_path = str(Path(old["probes"]["drained"]["path"]).with_name("config.json"))
        configs = [ref for ref in review["evidence_files"] if ref["path"] == config_path]
        require(len(configs) == 1, "Previous review did not bind the original container IDs")
        pinned = bound_document(configs[0])["original_container_ids"]
        require({name: row["id"] for name, row in originals.items()} == pinned
                and all(row["image"] == old["protected_inventory"]["service_images"][name]
                        for name, row in originals.items()), "Original containers differ from previous review")
        if sfh:
            gateway = originals[old["io"]["gateway_name"]]
            intent = bound_document(proof["sfh_receipt_files"]["kong-drain-intent.json"])
            require(intent["container"] == gateway["id"] and intent["image"] == gateway["image"]
                    and intent["restore_override"] == "" and re.fullmatch("[0-9a-f]{64}", intent["proxy_sha256"]),
                    "The SFH drain intent does not describe the restored gateway")
        return originals

    def verify_restored_containers(self, containers):
        originals = self.restored_containers
        observed = {}
        for item in containers:
            require(item["Image"] != self.plan["candidate_image"], "Staged candidate has a container reference")
            name = item["Name"].removeprefix("/")
            if name in originals:
                require(item["State"]["Running"], "An original container is not running")
                observed[name] = {"id": item["Id"], "image": item["Image"]}
        require(observed == originals, "Restored original container identity changed")

    def guard(self, owner, seconds=0):
        owner.assert_owned()
        require(self.owner is None or self.owner is owner, "Different production lock owner")
        self.owner = owner
        require(
            (self.deadline - self.clock()).total_seconds() > seconds, "Release deadline exhausted"
        )

    def run(self, args, timeout=90, **kwargs):
        self.guard(self.owner, timeout)
        return self.runner.run(args, timeout=timeout, **kwargs)

    def docker(self, *args, timeout=90):
        return self.run([self.cfg.get("docker_executable", "docker"), *args], timeout=timeout)

    def inspect(self, name):
        result = json.loads(self.docker("inspect", name))
        require(len(result) == 1, "Ambiguous container identity")
        return result[0]

    def inventory(self):
        ids = sorted(
            set(self.docker("image", "ls", "--all", "--quiet", "--no-trunc").decode().split())
        )
        require(ids, "Empty full installed inventory")
        images = []
        for image_id in ids:
            value = json.loads(self.docker("image", "inspect", image_id))[0]
            require(value["Id"] == image_id, "Engine inventory ID ambiguity")
            images.append(
                dict(
                    id=image_id, layers=value["RootFS"]["Layers"], tags=value.get("RepoTags") or []
                )
            )
        container_ids = sorted(
            set(self.docker("container", "ls", "--all", "--quiet", "--no-trunc").decode().split())
        )
        containers = [self.inspect(cid) for cid in container_ids]
        running = {}
        for c in containers:
            if c["State"]["Running"]:
                # Full names, not a selected API-only filter. Plans use the same keys.
                name = c["Name"].removeprefix("/")
                require(name not in running, "Duplicate running container identity")
                running[name] = c["Image"]
        return dict(
            images=images,
            containers=containers,
            running=running,
            chain_ids=sorted({chain for i in images for chain in chains(i["layers"])}),
        )

    def configuration(self):
        """Reuse the actual config-readonly collector's exact hash conventions."""
        result = dict(file_sha256={}, runtime_sha256={}, compose_sha256={}, dependency_sha256={})
        for name in self.cfg["managed_names"] + [self.cfg["gateway_name"]]:
            d = self.inspect(name)
            result["runtime_sha256"][name] = fingerprint(
                {"config": d["Config"], "host": d["HostConfig"]}
            )
            if name == self.cfg["gateway_name"]:
                continue
            labels = d["Config"]["Labels"]
            argv = [
                self.cfg.get("docker_executable", "docker"),
                "compose",
                "--project-directory",
                labels["com.docker.compose.project.working_dir"],
                "-p",
                labels["com.docker.compose.project"],
            ]
            for filename in labels["com.docker.compose.project.config_files"].split(","):
                result["file_sha256"][filename] = stable_file(filename)[0]
                argv += ["-f", filename]
            resolved = json.loads(self.run(argv + ["config", "--format", "json"]))
            result["compose_sha256"][name] = fingerprint(resolved)
        for path in self.cfg["config_dependency_paths"]:
            result["dependency_sha256"][path] = stable_file(path)[0]
        for key in ("file_sha256", "runtime_sha256", "compose_sha256"):
            require(
                result[key] == self.config_binding[key], "Current effective configuration drift"
            )
        require(
            result["dependency_sha256"] == self.cfg["config_dependency_sha256"],
            "Effective dependency drift",
        )
        return result

    def target(self, database, *, drained=False):
        """Recompute the original target definition; permit only controlled stop states."""
        expected = self.target_binding["target"]
        rows = []
        for approved in expected["containers"]:
            d = self.inspect(approved["name"])
            state = "running" if d["State"]["Running"] else d["State"].get("Status", "exited")
            if drained and approved["name"] in self.cfg["managed_names"]:
                require(
                    not d["State"]["Running"] and d["Id"] == approved["container_id"],
                    "Controlled drain identity mismatch",
                )
                # The stable predeployment target anchor is retained, with the
                # actual stopped transition independently checked, not concealed.
                state = approved["state"]
            row = dict(
                name=approved["name"],
                container_id=d["Id"],
                image=d["Image"],
                state=state,
                mounts=ordered_target_mounts(
                    [
                        dict(source=m["Source"], destination=m["Destination"], rw=m["RW"])
                        for m in d["Mounts"]
                    ],
                    approved["mounts"],
                ),
                networks={
                    k: {"aliases": v["Aliases"]}
                    for k, v in d["NetworkSettings"]["Networks"].items()
                },
                source_labels={
                    k: v
                    for k, v in (d["Config"].get("Labels") or {}).items()
                    if k.startswith("com.costflow.source.")
                },
            )
            rows.append(row)
        observed = dict(
            schema=expected["schema"],
            ssh_alias=expected["ssh_alias"],
            database=database,
            containers=rows,
        )
        require(
            canonical(observed) == self.target_binding["target_sha256"],
            "Actual database/container target drift",
        )
        return canonical(observed)

    def ensure_descriptors(self):
        if not self.descriptors:
            for role in ("recovery", "candidate"):
                item = self.cfg["artifacts"][role]
                # An independently reviewed descriptor is calculated from the
                # sealed source TAR OFF TARGET. No uploaded source copy is free.
                descriptor = bound_document(item["descriptor"])
                require(
                    descriptor["config_id"] == item["config_id"]
                    and descriptor["oci_index"] == item["oci_index"],
                    "Archive index/platform/config identity drift",
                )
                require(
                    descriptor["archive_sha256"] == self.plan["artifact_sha256"][role]
                    and descriptor["archive_bytes"] == item["bytes"],
                    "Reviewed descriptor archive mismatch",
                )
                incumbent = verified_incumbent_binding(self.plan)
                if role == "recovery" and incumbent is not None:
                    require(all(descriptor[k] == v for k, v in incumbent.items()),
                            "Verified incumbent archive descriptor drift")
                self.descriptors[role] = descriptor
        return self.descriptors

    def filesystem(self, phase, captured):
        """Production same-filesystem proof requires the actual daemon mount namespace."""
        info = json.loads(self.docker("info", "--format", "{{json .}}"))
        require(
            info["ID"] == self.cfg["daemon_id"]
            and info["DockerRootDir"] == self.cfg["paths"]["docker"],
            "Docker daemon identity/root changed",
        )
        pid = int(
            self.run(["systemctl", "show", "docker", "--property=MainPID", "--value"]).strip()
        )
        require(
            pid > 0
            and Path(f"/proc/{pid}/comm").read_text().strip() == "dockerd"
            and os.readlink(f"/proc/{pid}/ns/mnt") == os.readlink("/proc/self/ns/mnt"),
            "Docker daemon backing filesystem is not this target namespace",
        )
        observations = {}
        for role, path in self.cfg["paths"].items():
            raw = json.loads(
                self.run(["findmnt", "-J", "-T", path, "-o", "SOURCE,TARGET,FSTYPE,MAJ:MIN,UUID"])
            )
            mount = raw["filesystems"][0]
            observations[role] = dict(mount=mount, device=os.stat(path).st_dev)
        require(
            set(observations) == {"root", "docker", "staging", "temporary", "backup"},
            "Filesystem paths incomplete",
        )
        identity = fingerprint(observations["root"])
        require(
            all(fingerprint(v) == identity for v in observations.values()),
            "Production paths span filesystems",
        )
        s = os.statvfs(self.cfg["paths"]["root"])
        total, free, available = (
            s.f_blocks * s.f_frsize,
            s.f_bfree * s.f_frsize,
            s.f_bavail * s.f_frsize,
        )
        usage = int(
            self.run(["df", "--output=pcent", self.cfg["paths"]["root"]])
            .decode()
            .splitlines()[-1]
            .strip()
            .rstrip("%")
        )
        return dict(
            filesystem_id=identity,
            mount=observations["root"]["mount"]["target"],
            stage=phase,
            captured_at=captured,
            total_bytes=total,
            used_bytes=total - free,
            free_bytes=free,
            available_bytes=available,
            path_filesystems=dict.fromkeys(observations, identity),
        ), usage

    def backup_window(self, captured, phase):
        schedule = self.cfg["independent_backup"]
        cron = self.run(["crontab", "-u", schedule["user"], "-l"])
        require(
            hashlib.sha256(cron).hexdigest() == schedule["crontab_sha256"]
            and schedule["line"] in cron.decode().splitlines()
            and schedule["line"].startswith("0 3 * * * " + schedule["script"]),
            "Backup schedule drift",
        )
        require(
            stable_file(schedule["script"])[0] == schedule["script_sha256"],
            "Independent backup script drift",
        )
        timezone = (
            self.run(["timedatectl", "show", "--property=Timezone", "--value"]).decode().strip()
        )
        require(
            timezone == schedule["timezone"] == "Asia/Shanghai", "Backup schedule timezone drift"
        )
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ")
            except FileNotFoundError:
                continue
            require(schedule["script"].encode() not in cmdline, "Independent backup process active")
        now = self.clock().astimezone(ZoneInfo(timezone))
        next_start = now.replace(hour=3, minute=0, second=0, microsecond=0)
        if next_start <= now:
            next_start += timedelta(days=1)
        return dict(
            schedule_evidence_sha256=fingerprint(schedule),
            process_checked_at=captured,
            process_active=False,
            next_start_at=next_start.isoformat(),
            transaction_deadline=self.plan["transaction_deadline"],
            remaining_worst_case_seconds=self.plan["phase_budget"][phase][
                "remaining_worst_case_seconds"
            ],
        )

    def backup_evidence(self, *, drained=False):
        self.guard(self.owner, 2 * self.backup.timeout)
        selected = self.completion["backup"]
        if self.baseline is None:
            self.baseline = self.backup.verify_archive(
                selected["path"], selected["sha256"], self.spec
            )
        self.guard(self.owner, self.backup.timeout)
        require(stable_file(selected["path"])[0] == selected["sha256"], "Selected backup changed")
        live = self.backup.live_projection(self.spec)
        self.guard(self.owner)
        target = self.target(live["database"], drained=drained)
        require(
            live["projection"] == self.baseline["projection"]
            and live["selected_state_sha256"]
            == self.completion["selected_state_sha256"]
            == self.plan["required_state_sha256"],
            "Selected backup does not cover required live projection",
        )
        _, st = stable_file(selected["path"])
        hourly = dict(
            kind="export",
            reference=selected["path"],
            target_sha256=target,
            complete=True,
            bytes=st.st_size,
            sha256=selected["sha256"],
            readback_verified=True,
            completed_at=datetime.fromtimestamp(st.st_mtime, UTC).isoformat(),
        )
        secondary = bound_document(self.refs["secondary_backup"])
        require(
            secondary["target_sha256"] == target,
            "Accepted secondary backup targets another database",
        )
        # Secondary completion/readback is an independently reviewed existing
        # record, never manufactured from the hourly dump or local mtime.
        return dict(hourly=hourly, daily_secondary=secondary), live, target

    def collect(self, phase, request_id, owner):
        self.guard(owner)
        require(phase in self.plan["phase_budget"], "Unexpected collection phase")
        self.ensure_descriptors()
        inv = self.inventory()
        if "pristine_resume" in self.plan:
            self.verify_restored_containers(inv["containers"])
        configuration = self.configuration()
        backups, live, target = self.backup_evidence()
        captured = self.clock().isoformat()
        filesystem, usage = self.filesystem(phase, captured)
        budget_items, seen = {}, set(inv["chain_ids"])
        for role in ("recovery", "candidate"):
            descriptor = self.descriptors[role]
            image_id = descriptor[
                "config_id" if self.cfg["engine_mode"] == "classic" else "oci_index"
            ]
            present = image_id in {i["id"] for i in inv["images"]}
            if present:
                verify_engine_image(
                    json.loads(self.docker("image", "inspect", image_id))[0],
                    descriptor,
                    self.cfg["engine_mode"],
                )
            staged = Path(self.cfg["stage_directory"]) / (role + ".tar")
            archive_present = staged.exists()
            if archive_present:
                require(
                    stable_file(staged)[0] == descriptor["archive_sha256"], "Staged archive changed"
                )
            new_layers = sum(
                i["allocation_model_bytes"]
                for i in descriptor["layers"]
                if i["chain_id"] not in seen
            )
            seen.update(i["chain_id"] for i in descriptor["layers"])
            budget_items[role] = dict(
                image_id=image_id,
                archive_sha256=descriptor["archive_sha256"],
                archive_allocated_bytes=descriptor["archive_allocated_bytes"],
                new_layer_bytes=new_layers,
                load_temporary_bytes=descriptor["load_temporary_bytes"],
                archive_present=archive_present,
                image_present=present,
            )
        allowances = dict(self.assumptions["allowances"])
        if phase == "before_switch":
            allowances["docker_metadata_bytes"] = 0
        remaining = (
            sum(
                i["archive_allocated_bytes"]
                for i in budget_items.values()
                if not i["archive_present"]
            )
            + sum(i["new_layer_bytes"] for i in budget_items.values() if not i["image_present"])
            + max(
                (
                    i["load_temporary_bytes"]
                    for i in budget_items.values()
                    if not i["image_present"]
                ),
                default=0,
            )
            + sum(allowances.values())
        )
        inventory = self.plan["protected_inventory"]
        installed = [i["id"] for i in inv["images"]]
        images = {key: inventory[key] for key in ("current", "rollback")}
        if inventory.get("retained"):
            images["retained"] = inventory["retained"]
        images.update(
            candidate=[self.plan["candidate_image"]]
            if self.plan["candidate_image"] in installed
            else [],
            installed=installed,
        )
        if not images["candidate"]:
            images.pop("candidate")
        # Capacity role bindings describe the planned identities even before load.
        capacity = dict(
            schema="costflow.remaining_peak_budget.v1",
            stage=phase,
            captured_at=captured,
            filesystem_id=filesystem["filesystem_id"],
            sample_sha256=fingerprint(filesystem),
            inventory_sha256=fingerprint(inv["images"]),
            measurement_evidence_sha256=fingerprint(self.descriptors),
            assumptions_review_sha256=self.refs["budget_assumptions"]["sha256"],
            load_order=["recovery", "candidate"],
            artifacts=budget_items,
            allowances=allowances,
            remaining_peak_bytes=remaining,
            lock=dict(
                path=owner.path,
                owner_sha256=owner.owner_sha256,
                held=True,
                acquired_at=owner.acquired_at.isoformat(),
            ),
            independent_backup_window=self.backup_window(captured, phase),
            recovery_backup="hourly",
            backup_coverage={
                "hourly": dict(
                    backup_sha256=fingerprint(backups["hourly"]),
                    covers_state_sha256=live["selected_state_sha256"],
                    readback_verified=True,
                )
            },
        )
        backup_bytes = int(
            self.run(["du", "-s", "-B1", "--", self.cfg["paths"]["backup"]]).split()[0]
        )
        result = dict(
            schema="costflow.production_deploy_gate.v1",
            operation="deployment",
            ready=True,
            phase=phase,
            request_id=request_id,
            captured_at=captured,
            target_sha256=target,
            configuration_sha256=fingerprint(configuration),
            budget_sha256=fingerprint(self.plan["phase_budget"]),
            required_state_sha256=live["selected_state_sha256"],
            filesystem=filesystem,
            capacity=capacity,
            sample_stage=phase,
            root_total_bytes=filesystem["total_bytes"],
            root_free_bytes=filesystem["available_bytes"],
            root_usage_percent=usage,
            projected_deploy_bytes=remaining,
            projected_post_deploy_free_bytes=filesystem["available_bytes"] - remaining,
            backup_dir_bytes=backup_bytes,
            backups=backups,
            images=images,
            installed_image_ids=installed,
            running_service_images=inv["running"],
            service_images=inventory["service_images"],
            rollback_service_images=inventory["rollback_service_images"],
        )
        incumbent = verified_incumbent_binding(self.plan)
        if incumbent is not None:
            result["verified_incumbent_recovery_config_id"] = incumbent["config_id"]
        self.latest = result
        return result

    def current_gate(self, owner):
        self.guard(owner)
        require(
            self.latest is not None and self.latest["phase"] == "before_switch",
            "No fresh switch gate",
        )
        inventory = self.plan["protected_inventory"]
        incumbent = verified_incumbent_binding(self.plan)
        return validate_production_deploy_gate(
            self.latest,
            expected_incumbent_recovery=None if incumbent is None else incumbent["config_id"],
            expected_current_image_ids=inventory["current"],
            expected_rollback_image_ids=inventory["rollback"],
            expected_candidate_image_ids=[self.plan["candidate_image"]],
            expected_retained_image_ids=inventory.get("retained", []),
            retained_approval=inventory.get("retained_approval"),
            expected_retained_approval_sha256=inventory.get("retained_approval_sha256", ""),
            required_service_images=inventory["service_images"],
            required_rollback_service_images=inventory["rollback_service_images"],
            expected_backup_target_sha256=self.plan["backup_target_sha256"],
            now=self.clock(),
        )

    def stage_and_verify(self, owner):
        self.guard(owner)
        contract = self.plan.get("operation") == "contract-091092"
        release_only = contract and self.plan.get("contract_release_only") is True
        if release_only and self.cfg.get("scope") != "isolated-rehearsal":
            require(self.contract_admission.release_only,
                    "Production contract release-only staging is not admitted")
        if contract:
            require(getattr(self, "contract_input_phase", None) == "archives",
                    "Contract protocol preflight must precede staging")
        require(
            self.latest and self.latest["phase"] == "before_stage", "Stage lacks fresh preflight"
        )
        directory = Path(self.cfg["stage_directory"])
        require(
            directory.is_absolute()
            and directory.parent == Path(self.cfg["paths"]["staging"]).resolve()
            and directory.name.startswith("costflow-2426-")
            and not directory.is_symlink(),
            "Unsafe staging path or unmeasured staging parent",
        )
        if "pristine_resume" in self.plan:
            require_private_release_directory(directory)
            require((release_only or self.plan.get("operation") == SFH_RECEIPT_UPDATE) and self.restored_containers
                    and {f.name for f in directory.iterdir()} == {"recovery.tar", "candidate.tar"},
                    "Restored staging directory is not the complete original pair")
            self.assert_reserve()
            for role, descriptor in self.descriptors.items():
                archive = directory / (role + ".tar")
                digest, metadata = stable_file(archive)
                require(metadata.st_uid == directory.stat().st_uid and metadata.st_nlink == 1
                        and metadata.st_size == descriptor["archive_bytes"] and digest == descriptor["archive_sha256"]
                        and inspect_archive(archive, digest, metadata.st_size) == descriptor,
                        "Restored archive differs from its reviewed descriptor")
                self.archives[role] = archive
            require(self.input_stream.read(1) == b"", "Restored attempt accepts no incoming archives")
            if contract:
                self.contract_input_phase = "complete"
            return
        require(not directory.exists(), "Existing staging attempt requires readback")
        directory.mkdir(mode=0o700)
        for role in ("recovery", "candidate"):
            descriptor = self.descriptors[role]
            target = directory / (role + ".tar.partial")
            h, written = hashlib.sha256(), 0
            source = self.cfg["artifacts"][role].get("source_path")
            require(
                not source or self.cfg.get("scope") == "isolated-rehearsal",
                "Production source copies are not budgeted; use the single bounded input pipe",
            )
            incoming = Path(source).open("rb") if source else self.input_stream
            require(incoming is not None, "Missing bounded archive input stream")
            try:
                with target.open("xb") as outgoing:
                    while written < descriptor["archive_bytes"]:
                        self.guard(owner)
                        self.assert_reserve()
                        # The production stream implements a deadline-bounded read.
                        block = incoming.read(
                            min(1024 * 1024, descriptor["archive_bytes"] - written)
                        )
                        require(block, "Archive input ended before fixed byte boundary")
                        written += len(block)
                        require(
                            written <= descriptor["archive_bytes"],
                            "Input exceeded approved archive size",
                        )
                        outgoing.write(block)
                        h.update(block)
                    outgoing.flush()
                    os.fsync(outgoing.fileno())
            finally:
                if source:
                    incoming.close()
            require(
                written == descriptor["archive_bytes"]
                and h.hexdigest() == descriptor["archive_sha256"],
                "Staging stream incomplete or changed",
            )
            require(
                stable_file(target)[0] == descriptor["archive_sha256"],
                "Target staging readback mismatch",
            )
            require(
                inspect_archive(target, descriptor["archive_sha256"], descriptor["archive_bytes"])
                == descriptor,
                "Received archive disagrees with reviewed descriptor",
            )
            if role == "candidate" and not source and (not contract or release_only):
                require(incoming.read(1) == b"", "Extra bytes beyond the fixed two-archive stream")
            target.rename(directory / (role + ".tar"))
            self.archives[role] = directory / (role + ".tar")
        if contract:
            self.contract_input_phase = "complete" if release_only else "export"

    def preflight_contract_transition(self, owner):
        """Under the original lock, before staging, loads or database sessions."""
        self.guard(owner)
        require(self.plan.get("operation") == "contract-091092",
                "Contract preflight requires its explicit profile")
        require(getattr(self, "contract_input_phase", None) is None,
                "Contract input cannot be replayed")
        if self.cfg.get("scope") == "isolated-rehearsal":
            require(self.plan.get("contract_release_only") is True
                    and self.plan.get("target_kind") == "isolated-local-rehearsal"
                    and self.backend is not None and self.backend.lock_owner is owner
                    and self.backend.contract_schema_phase.admission is None,
                    "Not an owned release-only rehearsal")
            self.contract_input_phase = "archives"
            return
        self.contract_admission.bind(self, owner)
        if self.contract_admission.release_only:
            # Same lock and two approved archives, without any identity/export frame.
            self.contract_input_phase = "archives"
            return
        from contract_transition_callback import preflight_before_changes
        from contract_transition_identity import read_contract_identity_frame

        self.contract_input_phase = "preflight"
        self.contract_transition_identity = read_contract_identity_frame(self.input_stream)
        preflight_before_changes(self, owner, self.contract_transition_identity)
        self.contract_input_phase = "archives"

    def finish_contract_input(self, owner):
        """Only after the bridge has consumed and validated its final frame."""
        self.guard(owner)
        require(self.plan.get("operation") == "contract-091092",
                "Contract stream completion requires its explicit profile")
        require(getattr(self, "contract_input_phase", None) == "export",
                "Contract export stream phase mismatch")
        require(self.input_stream.read(1) == b"", "Extra bytes beyond contract export frame")
        self.contract_input_phase = "complete"

    def assert_reserve(self):
        sample = os.statvfs(self.cfg["paths"]["staging"])
        require(
            sample.f_bavail * sample.f_frsize >= 12 * 1024**3,
            "Actual staging reserve exhausted; stop before next mutation",
        )

    def load_and_verify(self, role, expected_image, owner):
        self.guard(owner)
        descriptor = self.descriptors[role]
        require(
            expected_image
            == descriptor["config_id" if self.cfg["engine_mode"] == "classic" else "oci_index"],
            "Engine/archive image plan mismatch",
        )
        installed = self.inventory()
        require(
            self.latest is not None
            and {i["id"] for i in installed["images"]} == set(self.latest["installed_image_ids"]),
            "Inventory changed after the fresh phase sample",
        )
        existing = expected_image in {i["id"] for i in installed["images"]}
        if role == "recovery" and verified_incumbent_binding(self.plan) is not None:
            require(existing, "Protected incumbent disappeared; do not continue or reload it")
        if existing:
            value = json.loads(self.docker("image", "inspect", expected_image))[0]
            verify_engine_image(value, descriptor, self.cfg["engine_mode"])
            self.loaded[role] = "verified-existing"
            if not self.cfg.get("rehearsal_idempotent_load", False):
                return
            require(
                self.cfg.get("scope") == "isolated-rehearsal",
                "Idempotent rehearsal loading is not a production presence override",
            )
        require(
            self.latest and self.latest["phase"] == "before_" + role + "_load",
            "Load lacks fresh matching phase",
        )
        path = Path(self.cfg["stage_directory"]) / (role + ".tar")
        require(stable_file(path)[0] == descriptor["archive_sha256"], "Archive drift before load")
        for image in installed["images"]:
            require(
                not set(image.get("tags", [])) & set(descriptor["repo_tags"])
                or image["id"] == expected_image,
                "Archive tag would retarget another installed image",
            )
        self.check_import_temporary()
        before = {i["id"] for i in installed["images"]}
        try:
            self.docker(
                "image",
                "load",
                "--input",
                str(path),
                "--quiet",
                timeout=self.cfg["load_timeout_seconds"],
            )
        except BaseException:
            # A failed/timed-out client does not cancel daemon import. Keep the
            # owner for a bounded readonly sample; never retry load or switch.
            marker = {
                "role": role,
                "status": "uncertain-load-manual-readback-required",
                "terminal_state_proven": False,
                "automatic_retry_allowed": False,
            }
            try:
                marker["observed_image_ids"] = sorted(
                    set(
                        self.docker("image", "ls", "--all", "--quiet", "--no-trunc", timeout=10)
                        .decode()
                        .split()
                    )
                )
            except BaseException:
                marker["observation_failed"] = True
            with (Path(self.cfg["stage_directory"]) / "load-uncertain.json").open(
                "x", encoding="utf-8"
            ) as f:
                json.dump(marker, f)
                f.flush()
                os.fsync(f.fileno())
            raise RuntimeError(
                "Image load outcome uncertain; manual terminal-state readback required"
            ) from None
        after = self.inventory()
        require(
            {i["id"] for i in after["images"]} == before | {expected_image},
            "Load changed unexpected installed identities",
        )
        require(
            {i["id"]: i["layers"] for i in installed["images"]}
            == {i["id"]: i["layers"] for i in after["images"] if i["id"] in before},
            "Existing installed layer chains changed during load",
        )
        verify_engine_image(
            json.loads(self.docker("image", "inspect", expected_image))[0],
            descriptor,
            self.cfg["engine_mode"],
        )
        # Import temp must return to the reviewed pre-load directory listing.
        self.check_import_temporary()
        self.loaded[role] = (
            "idempotently-loaded-and-read-back" if existing else "loaded-and-read-back"
        )

    def check_import_temporary(self):
        require(
            not list(Path(self.cfg["paths"]["temporary"]).glob("docker-import-*")),
            "Unaccounted Docker import temporary remains",
        )

    def drained_readback(self, owner):
        self.guard(owner)
        require(self.backend is not None, "Controller is not bound")
        for name in self.cfg["managed_names"] + [self.cfg["gateway_name"]]:
            require(
                not self.inspect(name)["State"]["Running"], "Required drain boundary not reached"
            )
        self.backup_evidence(drained=True)
        captured = self.clock().isoformat()
        filesystem, _ = self.filesystem("before_switch", captured)
        require(
            filesystem["available_bytes"]
            - self.plan["phase_budget"]["before_switch"]["remaining_peak_bytes"]
            >= 12 * 1024**3,
            "Drained-boundary remaining reserve failed",
        )
        window = self.backup_window(captured, "before_switch")
        require(
            self.deadline < datetime.fromisoformat(window["next_start_at"]),
            "Backup schedule boundary changed",
        )

    def contract_schema_metadata(self, owner):
        """Optional read-only evidence, never an image-only migration exemption."""
        self.guard(owner)
        result = self.backup.read_contract_schema_metadata()
        owner.assert_owned()
        require(result["session"]["database"] == self.cfg["database"]["database"],
                "Contract metadata database target changed")
        return result

    def install_contract_phase(self, owner):
        """Original single-lock entry installs existing sessions, never a new lock."""
        if self.plan.get("operation") != "contract-091092":
            return
        from contract_schema_executor import FixedContractDatabase
        from phase9_business_api_deploy import _source_contract_preparation

        self.guard(owner)
        admission = self.contract_admission
        admission.guard(self, owner)
        # Open through the explicitly supplied existing-account transport only.
        # No fallback DSN, SET ROLE, credentials or implicit network is selected.
        maintenance, runtime, metadata = self.contract_sessions(owner, self)
        self.active_contract_sessions = (maintenance, runtime)
        root = Path(__file__).resolve().parents[1]
        database = FixedContractDatabase(maintenance, runtime, root=root, scope="production",
            reviewed_metadata=metadata, owner=owner, release_io=self, admission=admission)
        self.backend.contract_schema_phase = FixedContractSchemaPhase(
            _source_contract_preparation(), database, root=root, scope="production", admission=admission)
        database.preflight_fixed_ddl()

    def close_contract_sessions(self, owner):
        """Close both owned sessions even if one close fails; never reconnect."""
        failures = []
        try:
            owner.assert_owned()
        except BaseException as exc:
            failures.append(type(exc).__name__)
        for connection in getattr(self, "active_contract_sessions", ()):
            try:
                connection.close()
            except BaseException as exc:
                failures.append(type(exc).__name__)
        self.active_contract_sessions = ()
        require(not failures, "Contract session close outcome requires inspection")

    def finish_contract_business_transition(self, owner):
        """Do not resume jobs on an unconfirmed rebuild or stale manual preview."""
        self.guard(owner)
        self.contract_admission.guard(self, owner)
        require(not self.inspect(self.cfg["managed_names"][1])["State"]["Running"]
                and not self.inspect(self.cfg["gateway_name"])["State"]["Running"],
                "Business transition requires worker and ingress to stay drained")
        require(not self.contract_admission.release_only
                and not self.contract_admission.business_transition_started,
                "Business transition is not admitted or cannot be replayed")
        self.contract_admission.business_transition_started = True
        result = self.contract_business_transition(owner)
        require(getattr(self, "contract_input_phase", None) == "complete",
                "Contract export stream completion unproven")
        require(isinstance(result, dict) and result.get("result") == "passed"
                and result.get("candidate_image") == self.plan["candidate_image"]
                and result.get("migration_versions") == ["091", "092"]
                and result.get("current_manual_choices_preserved") is True
                and result.get("ledger_replacement_readback") is True
                and result.get("reidentification_readback") is True
                and result.get("summary_export_readback") is True,
                "Business transition outcome unproven; jobs remain drained")
        self.contract_admission.guard(self, owner)
        return result

    def bind_contract_connections(self, owner, maintenance, runtime, reviewed_metadata):
        """Bind concrete existing sessions under the same isolated lock owner."""
        from contract_schema_executor import FixedContractDatabase
        from phase9_business_api_deploy import _source_contract_preparation

        self.guard(owner)
        require(self.cfg.get("scope") == "isolated-rehearsal", "Contract executor is not production-admitted")
        require(self.backend is not None and self.backend.lock_owner is owner,
                "Contract sessions require the installed transaction owner")
        root = Path(__file__).resolve().parents[1]
        database = FixedContractDatabase(maintenance, runtime, root=root,
            scope="isolated-rehearsal", reviewed_metadata=reviewed_metadata, owner=owner,
            release_io=self)
        self.backend.contract_schema_phase = FixedContractSchemaPhase(
            _source_contract_preparation(), database, root=root, scope="isolated-rehearsal")

    def contract_database_target(self, owner):
        """Revalidate the exact owned Docker DB and its isolated TCP boundary."""
        self.guard(owner)
        if self.cfg.get("scope") == "production":
            from contract_production_admission import ContractProductionAdmission
            admission = getattr(self, "contract_admission", None)
            require(type(admission) is ContractProductionAdmission,
                    "Production contract database admission missing")
            return admission.target(self, owner)
        require(self.plan.get("target_kind") == "isolated-local-rehearsal"
                and self.cfg.get("scope") == "isolated-rehearsal", "Not an isolated DB target")
        name = self.cfg["database"]["container"]
        require(name.startswith("costflow-2426-rehearsal-"), "Unowned contract database name")
        require(docker_daemon_id(self.docker("info", "--format", "{{.ID}}")) == self.cfg["daemon_id"],
                "Isolated database Docker daemon changed")
        approved = [c for c in self.target_binding["target"]["containers"] if c["name"] == name]
        require(len(approved) == 1, "Database container absent from reviewed target")
        actual = self.inspect(name)
        require(actual["Id"] == approved[0]["container_id"] and actual["Image"] == approved[0]["image"]
                and actual["State"]["Running"], "Reviewed database container changed")
        require(not actual["HostConfig"].get("PortBindings") and not actual["HostConfig"].get("Binds"),
                "Contract database must have no published ports or host binds")
        networks = actual["NetworkSettings"]["Networks"]
        require(len(networks) == 1, "Contract database must have one isolated network")
        network = next(iter(networks.values()))
        network_info = json.loads(self.docker("network", "inspect", network["NetworkID"]))
        require(len(network_info) == 1 and network_info[0].get("Internal") is True,
                "Contract database network is not internal")
        identity = self.backup.read_database_identity()
        require(identity == self.target_binding["target"]["database"], "Reviewed database identity changed")
        require(bool(network["IPAddress"]), "Isolated database address missing")
        return dict(host=network["IPAddress"], port=5432, database=identity["database"],
                    system_identifier=identity["system_identifier"], container_id=actual["Id"], image=actual["Image"])

    def final_readback(self, owner, reverse=False):
        self.guard(owner)
        require(self.backend is not None, "Controller is not bound")
        self.backend.verify(reverse)
        expected = self.plan["recovery_image" if reverse else "candidate_image"]
        inv = self.inventory()
        require(
            {i["id"] for i in inv["images"]} == set(self.latest["installed_image_ids"]),
            "Final installed inventory drift",
        )
        current = dict(self.plan["protected_inventory"]["service_images"])
        for name in self.cfg["managed_names"]:
            current[name] = expected
        require(inv["running"] == current, "Final complete running-service inventory drift")
        database = self.backup.read_database_identity()
        require(
            database == self.target_binding["target"]["database"], "Final database target drift"
        )
        archive_sha, archive_stat = stable_file(self.completion["backup"]["path"])
        require(
            archive_sha == self.completion["backup"]["sha256"]
            and archive_stat.st_size == self.completion["backup"]["bytes"],
            "Final recovery archive changed",
        )
        self.backend.hook("external")


class FixedContractSchemaPhase:
    """Fixed 091/092 adapter for the existing isolated transaction only.

    There is no CLI, production admission, SQL-file discovery or version bypass.
    The database adapter must preserve one transaction for the exact SQL pair and
    ledger records. A failed apply is never retried here, including lost replies.
    Runtime checks must come from the runtime connection, not maintenance SET ROLE.
    """

    def __init__(self, preparation, database, *, root, scope, admission=None):
        from single_lock_release import ContractMigrationProgress

        if scope != "isolated-rehearsal":
            from contract_production_admission import ContractProductionAdmission
            require(scope == "production" and type(admission) is ContractProductionAdmission,
                    "Contract phase requires isolated rehearsal or exact production admission")
            admission.guard(database.release_io, database.owner)
        self.admission = admission
        self.progress = ContractMigrationProgress(preparation)
        self.baseline = tuple(dict(row) for row in preparation["baseline"])
        from phase9_shadow_gate import discover_migrations

        expected = tuple(dict(version=m.version, filename=m.filename, ledger_sha256=m.sha256)
                         for m in discover_migrations(root))
        require(self.baseline == expected, "Contract baseline differs from source catalog")
        self.database, self.root = database, root
        self.attempted = False

    def apply(self, owner):
        from contract_schema_executor import bind_existing_baseline

        from business_api import source_contract_schema as schema

        require(not self.attempted, "Fixed migration cannot be retried")
        owner.assert_owned()
        contracts = schema.migration_contracts(self.root)
        rows = self.database.read_ledger()
        self.baseline = bind_existing_baseline(rows, self.root)
        schema.validate_ledger(rows, self.baseline, applied=False)
        self.progress.preflight(owner)
        self.attempted = True
        self.progress.migration_started()
        try:
            self.database.apply_fixed_091_092(contracts)
        except BaseException:
            self.progress.migration_readback("unknown")
            raise
        self.reconcile(owner)
        require(self.progress.state == "additive_schema_verified", "Fixed schema not proven")

    def reconcile(self, owner):
        from business_api import source_contract_schema as schema

        require(owner is self.progress.owner, "Different contract phase lock owner")
        owner.assert_owned()
        try:
            rows = self.database.read_ledger()
            try:
                schema.validate_ledger(rows, self.baseline, applied=True)
            except ValueError:
                schema.validate_ledger(rows, self.baseline, applied=False)
                require(self.database.read_baseline_schema_absent() is True,
                        "Baseline ledger does not prove schema rollback")
                self.progress.migration_readback("exact_baseline")
                return
            runtime = self.database.read_runtime_schema()
            schema.validate_schema_readback(runtime["checks"], trigger_body=runtime["body"], root=self.root)
        except BaseException:
            self.progress.migration_readback("unknown")
            raise
        self.progress.migration_readback("exact_091_092")

    def candidate_started(self, owner):
        require(owner is self.progress.owner, "Different contract phase lock owner")
        self.progress.candidate_started()

    def candidate_readback(self, owner, outcome):
        require(owner is self.progress.owner, "Different contract phase lock owner")
        self.progress.candidate_readback(outcome)

    def reconcile_candidate(self, owner, outcome):
        require(owner is self.progress.owner, "Different contract phase lock owner")
        self.progress.reconcile_candidate(outcome)

    def require_retained_schema_recovery(self, owner):
        # No image is claimed compatible merely because additive columns remain.
        # Production/recovery-image qualification is intentionally not wired yet.
        owner.assert_owned()
        require(owner is self.progress.owner, "Different contract phase lock owner")
        if self.admission is not None:
            release_io = self.database.release_io
            self.progress.assert_automatic_recovery_safe(
                receipt_directory=release_io.backend.root)
            self.admission.recovery(release_io, owner)
            from business_api import source_contract_schema as schema
            schema.validate_ledger(self.database.read_ledger(), self.baseline, applied=True)
            runtime = self.database.read_runtime_schema()
            schema.validate_schema_readback(runtime["checks"], trigger_body=runtime["body"], root=self.root)
            return
        raise RuntimeError("Retained 091/092 recovery image compatibility is not qualified")


class BoundedInputPipe:
    """One unbuffered pipe, concatenated recovery then candidate, no target source TAR.

    A transport may feed this pipe only as part of the owner's invocation. This
    module neither opens SSH nor uploads before ownership. Partial files remain
    on failure for explicit readback; there is no automatic retry or deletion.
    """

    def __init__(self, deadline, *, fd=None, clock=lambda: datetime.now(UTC)):
        self.fd = sys.stdin.fileno() if fd is None else fd
        self.deadline, self.clock = deadline, clock

    def read(self, size):
        seconds = (self.deadline - self.clock()).total_seconds()
        require(
            seconds > 0 and select.select([self.fd], [], [], seconds)[0],
            "Archive input deadline expired",
        )
        return os.read(self.fd, size)
