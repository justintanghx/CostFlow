"""Single-owner release orchestration. The entry requires independently reviewed inputs.

One owner holds the existing backup/deployment flock, without outer/nested flock,
through fresh checks, staging, serial image loads, switch, recovery and readback.
Synthetic adapters prove ordering only; they cannot produce acceptance receipts.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import uuid
from datetime import datetime, timezone

from production_deploy_gate import (
    MAX_BACKUP_DIR_BYTES,
    MAX_DAILY_SECONDARY_AGE,
    MAX_EVIDENCE_AGE,
    MAX_HOURLY_AGE,
    _backup,
    clean_image_ids,
    validate_remaining_capacity,
    validate_retained_approval,
)
from sfh_capacity_gate import validate_sfh_capacity
from sfh_release_binding import resident_recoveries

UTC = timezone.utc  # noqa: UP017 -- production Python 3.10 has no datetime.UTC.

LOCK_PATH = "/home/ubuntu/.costflow-production-write.lock"
PHASES = ("before_stage", "before_recovery_load", "before_candidate_load", "before_switch")


class ContractMigrationProgress:
    """Observation-only contract for a future fixed 091/092 lock-owned phase.

    This records state, never executes SQL, authorizes a release, or changes the
    current migration-free controller. A lost response is not proof of rollback.
    The caller must perform real readbacks with the same lock owner; synthetic
    transitions are not accepted rehearsal evidence.
    """

    def __init__(self, preparation):
        from business_api.source_contract_schema import MIGRATIONS, PROFILE

        actual = tuple((row.get("version"), row.get("filename"), row.get("ledger_sha256"))
                       for row in preparation.get("migrations", ()))
        if (preparation.get("schema") != "costflow.source_contract_release_preparation.v1"
                or preparation.get("profile") != PROFILE or actual != MIGRATIONS
                or preparation.get("ready") is not False
                or preparation.get("release_authorized") is not False
                or preparation.get("database_migration") != {
                    "version": "092", "filename": "092_source_contract_rebuilds.sql"}
                or preparation.get("scheduler_093") != {
                    "included": False, "activation_authorized": False}):
            raise ValueError("Exact unapproved 091/092 preparation package required")
        # Keep immutable identities rather than a mutable caller-owned package.
        self.migrations = actual
        self.profile = PROFILE
        self.state = "preparation"
        self.owner = None

    def preflight(self, owner):
        self._expect("preparation")
        owner.assert_owned()
        self.owner = owner
        self.state = "baseline_verified"

    def migration_started(self):
        self._expect("baseline_verified")
        self._owned()
        self.state = "migration_outcome_pending"

    def migration_readback(self, outcome):
        self._expect("migration_outcome_pending", "uncertain_migration")
        self._owned()
        # Only complete original or complete 091+092 post-state is resumable.
        # A partial/foreign ledger or unavailable readback requires intervention.
        if outcome == "exact_baseline":
            self.state = "aborted_baseline_retained"
        elif outcome == "exact_091_092":
            self.state = "additive_schema_verified"
        else:
            self.state = "uncertain_migration"

    def candidate_started(self):
        self._expect("additive_schema_verified")
        self._owned()
        self.state = "candidate_outcome_pending"

    def candidate_readback(self, outcome):
        self._expect("candidate_outcome_pending")
        self._owned()
        if outcome == "exact_candidate_ready":
            self.state = "candidate_observed"
        elif outcome == "confirmed_failed":
            self.state = "compatible_recovery_required"
        else:
            self.state = "uncertain_candidate"

    def reconcile_candidate(self, outcome):
        self._expect("uncertain_candidate")
        self._owned()
        if outcome == "exact_candidate_ready":
            self.state = "candidate_observed"
        elif outcome == "confirmed_stopped":
            self.state = "compatible_recovery_required"
        # An unresolved daemon outcome is never changed to failed automatically.

    def recovery_readback(self, *, old_image_ready, exact_091_092_retained):
        self._expect("compatible_recovery_required")
        self._owned()
        self.state = ("recovery_observed" if old_image_ready is True
                      and exact_091_092_retained is True else "recovery_incomplete")

    def _owned(self):
        if self.owner is None:
            raise RuntimeError("Contract phase requires the original lock owner")
        self.owner.assert_owned()

    def _expect(self, *states):
        if self.state not in states:
            raise RuntimeError("Contract phase transition is not permitted")


def require(value, message):
    if not value:
        raise RuntimeError(message)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class ProductionWriteLock:
    """Open an existing regular inode; never create, replace or chmod this lock.

    Do not pass the descriptor to child commands. The parent waits for every
    bounded operation. Process-death and uncertain daemon completion remain real
    rehearsal/manual-readback requirements, not automatic resume permission.
    """

    def __init__(self, path=LOCK_PATH):
        self.path = str(path)

    def __enter__(self):
        import fcntl

        self.fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(self.fd)
            require(stat.S_ISREG(info.st_mode), "Production lock is not a regular file")
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.identity = (info.st_dev, info.st_ino)
            self.pid = os.getpid()
            self.active = True
            self.assert_owned()
            self.acquired_at = datetime.now(UTC)
            self.owner_sha256 = fingerprint(
                {"pid": self.pid, "inode": self.identity, "nonce": uuid.uuid4().hex}
            )
            return self
        except BaseException:
            os.close(self.fd)
            raise

    def assert_owned(self):
        require(self.active and self.pid == os.getpid(), "Production lock ownership lost")
        info = os.stat(self.path, follow_symlinks=False)
        opened = os.fstat(self.fd)
        require(
            stat.S_ISREG(info.st_mode)
            and (info.st_dev, info.st_ino) == self.identity == (opened.st_dev, opened.st_ino),
            "Production lock inode changed",
        )

    def __exit__(self, *_):
        self.active = False
        os.close(self.fd)


def validate_inventory(binding, candidate, recovery, *, resident=None):
    """No inferred roles, filtered installed set, or four-image fallback."""
    require(
        isinstance(binding, dict)
        and binding.get("scope") == "all-installed-images-and-running-services",
        "Missing complete approved protected-image inventory",
    )
    require(
        binding.get("source_report_sha256") and binding.get("review_sha256"),
        "Missing authoritative inventory source/review binding",
    )
    current = clean_image_ids(binding["current"], field="full current")
    rollback = clean_image_ids(binding["rollback"], field="full rollback")
    retained = validate_retained_approval(
        binding.get("retained", []),
        binding.get("retained_approval"),
        binding.get("retained_approval_sha256", ""),
    )
    require(
        not current & rollback and candidate not in current | rollback, "Protected roles overlap"
    )
    require(not retained & (current | rollback | {candidate}), "Retained roles overlap")
    if not resident:
        require(recovery in rollback, "Compatible bridge must remain a rollback role")
    services = binding["service_images"]
    require(
        isinstance(services, dict) and set(services.values()) == current,
        "Full current roles must match all running service identities",
    )
    require(
        set(binding["rollback_evidence"]) == rollback
        and all(binding["rollback_evidence"].values()),
        "Every rollback image requires existing reviewed eligibility evidence",
    )
    recoveries = binding["rollback_service_images"]
    if resident:
        require(
            all(recoveries.get(name) == image == services.get(name) for name, image in resident.items())
            and set(recoveries) == set(resident),
            "Resident recovery must be the approved current image for each service",
        )
    else:
        require(set(recoveries.values()) <= rollback, "Rollback service maps are outside protected rollback roles")
    installed = clean_image_ids(binding["installed_before"], field="full installed")
    require(
        installed == (current | rollback | retained) - ({recovery} if not resident else set()),
        "Unreconciled installed images: no omission, cleanup or relabeling allowed",
    )
    return binding


def validate_refresh(
    snapshot, plan, phase, request_id, started_at, now, installed_expected, owner_sha256
):
    """Require a new observation begun under this lock, not a cached JSON gate."""
    require(
        snapshot.get("phase") == phase and snapshot.get("request_id") == request_id,
        "Fresh evidence request/phase mismatch",
    )
    captured = datetime.fromisoformat(snapshot["captured_at"].replace("Z", "+00:00"))
    require(
        captured.tzinfo is not None
        and started_at <= captured <= now
        and now - captured <= MAX_EVIDENCE_AGE,
        "Unlocked, stale or future evidence",
    )
    require(
        snapshot.get("target_sha256") == plan["backup_target_sha256"], "Production target drift"
    )
    require(
        snapshot.get("configuration_sha256") == plan["configuration_sha256"], "Configuration drift"
    )
    require(snapshot.get("budget_sha256") == fingerprint(plan["phase_budget"]), "Budget drift")
    budget = plan["phase_budget"][phase]
    for key in ("remaining_peak_bytes", "max_consumed_bytes"):
        require(type(budget[key]) is int and budget[key] >= 0, "Invalid phase budget")
    require(
        budget.get("new_backup_bytes") == 0,
        "New backup requires separate completion and recomputation",
    )
    resident = resident_recoveries(plan)
    if resident:
        capacity = validate_sfh_capacity(snapshot, now=now, resident_recoveries=resident)
        database_start = datetime.fromisoformat(snapshot["database_snapshot_started_at"])
        require(started_at <= database_start <= captured and now - database_start <= MAX_EVIDENCE_AGE,
                "SFH selected-state snapshot is stale or predates the phase refresh")
        scratch = snapshot["projection_scratch"]
        require(
            all(
                row["scratch_device"] != scratch["root_device"]
                and 0 <= row["peak_spill_bytes"] <= scratch["max_bytes"]
                and row["minimum_mem_available_bytes"] >= scratch["memory_reserve_bytes"]
                and 0 < row["elapsed_seconds"] <= MAX_EVIDENCE_AGE.total_seconds()
                for row in (scratch["live"], scratch["archive"])
            ),
            "SFH scratch or memory evidence does not cover the declared budget",
        )
    else:
        capacity = validate_remaining_capacity(snapshot, now=now)
    window = snapshot["capacity"]["independent_backup_window"]
    require(
        window["transaction_deadline"] == plan["transaction_deadline"]
        and window["remaining_worst_case_seconds"] == budget["remaining_worst_case_seconds"],
        "Independent backup exclusion window drift",
    )
    require(
        snapshot["capacity"]["lock"]["owner_sha256"] == owner_sha256,
        "Evidence belongs to another lock owner",
    )
    release_images = {"candidate": plan["candidate_image"], **(resident or {"recovery": plan.get("recovery_image")})}
    for role, image_id in release_images.items():
        item = snapshot["capacity"]["artifacts"][role]
        require(
            item["image_id"] == image_id
            and item["archive_sha256"] == plan["artifact_sha256"][role],
            "Fixed release artifact drift",
        )
    require(
        capacity["remaining_peak_bytes"] == budget["remaining_peak_bytes"],
        "Remaining phase budget drift",
    )
    require(
        type(snapshot["backup_dir_bytes"]) is int
        and 0 <= snapshot["backup_dir_bytes"] <= MAX_BACKUP_DIR_BYTES,
        "Backup directory capacity failed",
    )
    require(
        set(snapshot["backups"]) == {"hourly", "daily_secondary"}, "Required backup set missing"
    )
    require(
        snapshot.get("required_state_sha256") == plan["required_state_sha256"],
        "Latest required production state drift",
    )
    for name, age in (("hourly", MAX_HOURLY_AGE), ("daily_secondary", MAX_DAILY_SECONDARY_AGE)):
        backup = snapshot["backups"][name]
        _backup(
            backup,
            field=name,
            now=now,
            maximum=age,
            expected_target_sha256=plan["backup_target_sha256"],
        )
    raw = snapshot["installed_image_ids"]
    installed = clean_image_ids(raw, field="fresh all installed")
    require(
        len(raw) == len(installed) and installed == installed_expected,
        "Installed image inventory drift or omitted image",
    )
    require(
        snapshot["running_service_images"] == plan["protected_inventory"]["service_images"],
        "All-running-service image drift or omitted infrastructure",
    )
    return snapshot


def locked_release(backend, *, lock_factory=ProductionWriteLock, clock=lambda: datetime.now(UTC)):
    """No mutation is possible before acquire + refresh + full evidence validation.

    The production CLI requires exact-byte real rehearsal and independent
    review. release_io supplies synchronous stage/readback/load/collect with
    exact artifact hashes, bounded outcomes and no nested lock or cleanup.
    """
    plan = backend.plan
    resident = resident_recoveries(plan)
    validate_inventory(plan.get("protected_inventory"), backend.candidate, backend.recovery, resident=resident)
    require(
        getattr(backend, "release_io", None) is not None,
        "Missing reviewed under-lock collector, staging and serial-load adapter",
    )
    installed = set(plan["protected_inventory"]["installed_before"])
    initial_free = None
    with lock_factory() as owner:
        backend.lock_owner = owner
        try:

            def refresh(phase):
                nonlocal initial_free
                owner.assert_owned()
                started = clock()
                request_id = uuid.uuid4().hex
                observation = backend.release_io.collect(phase, request_id, owner)
                owner.assert_owned()
                result = validate_refresh(
                    observation,
                    plan,
                    phase,
                    request_id,
                    started,
                    clock(),
                    installed,
                    owner.owner_sha256,
                )
                free = result["root_free_bytes"]
                if initial_free is None:
                    initial_free = free
                require(
                    initial_free - free <= plan["phase_budget"][phase]["max_consumed_bytes"],
                    "Observed capacity use exceeded approved phase budget",
                )
                if resident:
                    backend.release_io.accept_sfh_snapshot(result, owner)
                return result

            refresh("before_stage")
            owner.assert_owned()
            if plan.get("operation") == "contract-091092":
                backend.release_io.preflight_contract_transition(owner)
                owner.assert_owned()
            backend.release_io.stage_and_verify(owner)
            loads = [("candidate", backend.candidate)]
            if not resident:
                loads.insert(0, ("recovery", backend.recovery))
            for role, image in loads:
                refresh("before_" + role + "_load")
                owner.assert_owned()
                backend.release_io.load_and_verify(role, image, owner)
                installed.add(image)
            refresh("before_switch")
            if plan.get("operation") == "contract-091092":
                backend.release_io.install_contract_phase(owner)
            # The same owner remains installed for transaction and recovery. No
            # second flock, background process, or unlocked handoff is used.
            backend.switch_transaction()
            owner.assert_owned()
        finally:
            try:
                if plan.get("operation") == "contract-091092":
                    backend.release_io.close_contract_sessions(owner)
            finally:
                backend.lock_owner = None
