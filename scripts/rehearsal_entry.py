"""Isolated Linux/Docker Desktop rehearsal, never a production deployment gate.

Uses the actual adapter and transaction. Does not change the reviewed d144
production presence/single-filesystem rules or produce an acceptance receipt.
The caller supplies separately reviewed target-local configuration and probes.
"""

import argparse
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

from artifact_identity import verify_engine_image
from image_only_controller import (
    CANDIDATE,
    GATEWAY,
    NAMES,
    RECOVERY,
    DockerBackend,
    bound_json,
    transaction,
    validate_bindings,
)
from release_io import LocalReleaseIO, fingerprint, require
from single_lock_release import ProductionWriteLock

DESKTOP_STORAGE_READ = r"""set -eu
set -- $(pidof dockerd)
[ "$#" -eq 1 ]
p="$1"
printf 'PID %s\n' "$p"
printf 'NS '; readlink /proc/"$p"/ns/mnt
printf 'DAEMON '; stat -Lc '%d %i' /proc/"$p"/root/var/lib/docker
printf 'HOST '; stat -Lc '%d %i' /mnt/docker-desktop-disk/data/docker
awk '$5 == "/var/lib" {print "MOUNT " $0}' /proc/"$p"/mountinfo
printf 'ROOT '; nsenter -t "$p" -m -- stat -f -c '%i %S %b %f %a' /var/lib/docker
printf 'TEMP '; nsenter -t "$p" -m -- stat -f -c '%i %S %b %f %a' /var/lib/docker/tmp
imports=$(nsenter -t "$p" -m -- find /var/lib/docker/tmp -maxdepth 1 -name 'docker-import-*' -print)
if [ -z "$imports" ]; then printf 'IMPORTS 0\n'; else printf 'IMPORTS '; printf '%s\n' "$imports" | wc -l; fi
"""


def desktop_storage(io):
    """Fresh real backing namespace, host volume cap, and unchanged daemon ID."""
    before = json.loads(io.docker("info", "--format", "{{json .}}"))
    require(
        before["ID"] == io.cfg["daemon_id"] and before["DockerRootDir"] == "/var/lib/docker",
        "Rehearsal daemon identity changed",
    )
    raw = io.run(
        ["wsl.exe", "-d", "docker-desktop", "--exec", "sh", "-s"],
        input=DESKTOP_STORAGE_READ.encode(),
    ).decode()
    rows = {}
    for line in raw.splitlines():
        key, value = line.split(" ", 1)
        require(key not in rows, "Ambiguous backing mount observation")
        rows[key] = value.strip()
    require(
        set(rows) == {"PID", "NS", "DAEMON", "HOST", "MOUNT", "ROOT", "TEMP", "IMPORTS"}
        and rows["DAEMON"] == rows["HOST"]
        and int(rows["PID"]) > 0,
        "Docker backing path is not daemon data path",
    )
    fields = rows["MOUNT"].split()
    split = fields.index("-")
    require(
        fields[3:5] == ["/data", "/var/lib"] and fields[split + 1] == "ext4",
        "Docker Desktop backing mount changed",
    )

    def parse_stat(row):
        fsid, block, total, free, available = row.split()
        b, t, f, a = map(int, (block, total, free, available))
        require(b > 0 and 0 <= a <= f <= t, "Invalid real backing statvfs")
        return dict(fsid=fsid, block=b, total=t * b, free=f * b, available=a * b)

    root, temporary = map(parse_stat, (rows["ROOT"], rows["TEMP"]))
    require(
        root["fsid"] == temporary["fsid"] and root["block"] == temporary["block"],
        "Docker temporary spans an unbudgeted store",
    )
    host_free = int(
        io.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "-"],
            input=b"[Console]::WriteLine(([IO.DriveInfo]::new('C:\\')).AvailableFreeSpace)\n",
        ).strip()
    )
    require(host_free > 0, "Host volume capacity missing")
    after = json.loads(io.docker("info", "--format", "{{json .}}"))
    require(after["ID"] == before["ID"], "Daemon replaced during storage sampling")
    return dict(
        daemon_id=before["ID"],
        namespace=rows["NS"],
        mount=rows["MOUNT"],
        import_temporary_count=int(rows["IMPORTS"]),
        backing=root,
        temporary=temporary,
        host_volume="C:",
        host_available=host_free,
        usable_available=min(root["available"], temporary["available"], host_free),
    )


class RehearsalIO(LocalReleaseIO):
    def check_import_temporary(self):
        require(
            desktop_storage(self)["import_temporary_count"] == 0,
            "Real daemon import temporary remains",
        )

    def collect_rehearsal(self, phase, owner):
        self.guard(owner)
        self.ensure_descriptors()
        inv = self.inventory()
        expected = set(self.plan["protected_inventory"]["installed_before"])
        require(
            {i["id"] for i in inv["images"]} == expected, "Full rehearsal installed inventory drift"
        )
        require(
            inv["running"] == self.plan["protected_inventory"]["service_images"],
            "Full rehearsal running inventory drift",
        )
        for _role, d in self.descriptors.items():
            verify_engine_image(
                json.loads(self.docker("image", "inspect", d["oci_index"]))[0], d, "oci"
            )
        configuration = self.configuration()
        require(
            fingerprint(configuration) == self.plan["configuration_sha256"],
            "Approved configuration drift",
        )
        _, live, target = self.backup_evidence()
        store = desktop_storage(self)
        host = os.statvfs(self.cfg["paths"]["staging"])
        copy_bytes = (
            sum(d["archive_allocated_bytes"] for d in self.descriptors.values())
            if phase == "before_stage"
            else 0
        )
        # Even existing-image load is really invoked, so temporary is NOT zero.
        pending = (
            ["recovery", "candidate"]
            if phase in ("before_stage", "before_recovery_load")
            else (["candidate"] if phase == "before_candidate_load" else [])
        )
        growth = sum(self.assumptions["allowances"].values())
        peak = (
            max((self.descriptors[r]["load_temporary_bytes"] for r in pending), default=0) + growth
        )
        require(
            host.f_bavail * host.f_frsize - copy_bytes - growth >= 12 * 1024**3
            and store["usable_available"] - peak - copy_bytes >= 12 * 1024**3,
            "Real rehearsal staging/backing/host reserve failed",
        )
        self.latest = dict(
            phase=phase,
            captured_at=self.clock().isoformat(),
            installed_image_ids=sorted(expected),
            target_sha256=target,
            required_state_sha256=live["selected_state_sha256"],
            projected_deploy_bytes=growth,
            storage=store,
            staging_available=host.f_bavail * host.f_frsize,
            remaining_staging_bytes=copy_bytes + growth,
            remaining_engine_bytes=peak,
            scope="isolated-rehearsal-not-production-capacity",
            production_ready=False,
        )
        return self.latest

    def current_gate(self, owner):
        self.guard(owner)
        require(
            self.latest["phase"] == "before_switch"
            and self.clock() - datetime.fromisoformat(self.latest["captured_at"])
            < timedelta(minutes=10),
            "Missing fresh local switch observation",
        )
        return self.latest

    def drained_readback(self, owner):
        self.guard(owner)
        for name in self.cfg["managed_names"] + [self.cfg["gateway_name"]]:
            require(not self.inspect(name)["State"]["Running"], "Local drain boundary not reached")
        self.backup_evidence(drained=True)
        store = desktop_storage(self)
        require(
            store["usable_available"] - sum(self.assumptions["allowances"].values())
            >= 12 * 1024**3,
            "Drained local backing reserve failed",
        )


class RehearsalBackend(DockerBackend):
    def __init__(self, plan, release_io):
        require(
            plan["io"]["scope"] == "isolated-rehearsal" and plan["io"]["engine_mode"] == "oci",
            "Not an explicit local OCI rehearsal",
        )
        require(
            plan["target_kind"] == "isolated-local-rehearsal"
            and plan["io"]["database"]["container"] != "supabase-db",
            "Production database target forbidden",
        )
        # Fixed app/source/archive identity checks are not configurable.
        classic_plan = dict(plan, candidate_image=CANDIDATE, recovery_image=RECOVERY)
        validate_bindings(classic_plan)
        release_io.ensure_descriptors()
        for role, expected_config in [("candidate", CANDIDATE), ("recovery", RECOVERY)]:
            d = release_io.descriptors[role]
            require(
                d["config_id"] == expected_config and plan[role + "_image"] == d["oci_index"],
                "Local OCI/config chain is not the fixed release",
            )
        self.plan, self.release_io, self.lock_owner = plan, release_io, None
        # This isolated OCI rehearsal always uses its own fixed recovery archive.
        self.resident = None
        self.names = tuple(plan["io"]["managed_names"])
        self.services = tuple(plan["io"]["managed_services"])
        self.gateway_name = plan["io"]["gateway_name"]
        require(
            len(self.names) == len(self.services) == 2
            and not set(self.names) & set(NAMES)
            and self.gateway_name != GATEWAY
            and all(
                n.startswith("costflow-2426-rehearsal-") for n in (*self.names, self.gateway_name)
            ),
            "Rehearsal names collide with production or lack isolation prefix",
        )
        self.current = plan["current_image"]
        self.candidate, self.recovery = plan["candidate_image"], plan["recovery_image"]
        self.source, self.recovery_source = tuple(plan["source"]), tuple(plan["recovery_source"])
        self.inventory = plan["protected_inventory"]
        require(
            all(self.inventory["service_images"].get(n) == self.current for n in self.names),
            "Local managed current identities disagree",
        )
        require(
            all(
                self.inventory["rollback_service_images"].get(n) == self.recovery
                for n in self.names
            ),
            "Local rollback service identities disagree",
        )
        self.old, self.commands, self.hashes = {}, {}, {}
        self.root = Path(plan["receipt_directory"])
        release_io.bind(self)

    def validate_receipt_path(self):
        require(
            self.root.parent == Path(self.plan["io"]["paths"]["staging"]).resolve()
            and self.root.name.startswith("costflow-2426-rehearsal-"),
            "Unsafe local receipt directory",
        )


def run_rehearsal(plan, *, contract_sessions=None):
    require(os.name == "posix", "Run only in the reviewed local Linux environment")
    io = RehearsalIO(plan)
    backend = RehearsalBackend(plan, io)
    lock = Path(plan["io"]["lock_path"])
    require(
        lock.parent == Path(plan["io"]["paths"]["staging"]).resolve()
        and lock.name == ".costflow-2426-rehearsal.lock",
        "Unsafe rehearsal lock path",
    )
    with ProductionWriteLock(lock) as owner:
        backend.lock_owner = owner
        try:
            if contract_sessions is not None:
                # Explicit local Python API only; the production CLI has no
                # contract admission and this never opens or guesses a DSN.
                maintenance, runtime, reviewed_metadata = contract_sessions
                io.bind_contract_connections(owner, maintenance, runtime, reviewed_metadata)
            io.collect_rehearsal("before_stage", owner)
            io.stage_and_verify(owner)
            for role in ("recovery", "candidate"):
                io.collect_rehearsal("before_" + role + "_load", owner)
                io.load_and_verify(role, plan[role + "_image"], owner)
            io.collect_rehearsal("before_switch", owner)
            transaction(backend)
            return {
                "scope": "isolated-rehearsal",
                "production_ready": False,
                "loads": io.loaded,
                "production_first_load_peak_verified": False,
                "auth_scope": plan["auth_scope"],
            }
        finally:
            backend.lock_owner = None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--execute-isolated-rehearsal", action="store_true")
    args = parser.parse_args()
    require(args.execute_isolated_rehearsal, "Explicit isolated rehearsal execution required")
    print(json.dumps(run_rehearsal(bound_json(args.plan, args.plan_sha256))))


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        print(
            "Rehearsal did not complete. No production readiness claimed; inspect sanitized state."
        )
        raise SystemExit(1) from None
