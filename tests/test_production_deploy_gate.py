from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from production_capacity_fixture import with_capacity

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from production_deploy_gate import (  # noqa: E402
    SCHEMA,
    load_production_deploy_gate,
    validate_production_deploy_gate,
    validate_remaining_capacity,
)

NOW = datetime(2026, 9, 2, 8, 0, tzinfo=UTC)
CURRENT = "sha256:" + "a" * 64
ROLLBACK = "sha256:" + "b" * 64
CANDIDATE = "sha256:" + "c" * 64
BACKUP_TARGET = "9" * 64


def _payload() -> dict[str, object]:
    return with_capacity({
        "schema": SCHEMA,
        "captured_at": "2026-09-02T07:55:00+00:00",
        "root_total_bytes": 40 * 1024**3,
        "root_free_bytes": 23 * 1024**3,
        "root_usage_percent": 43,
        "projected_deploy_bytes": 2 * 1024**3,
        "projected_post_deploy_free_bytes": 21 * 1024**3,
        "backup_dir_bytes": 200 * 1024**2,
        "backups": {
            "hourly": {
                "kind": "export",
                "target_sha256": BACKUP_TARGET,
                "completed_at": "2026-09-02T07:00:00+00:00",
                "reference": "/opt/costflow/backups/hourly/current.dump",
                "bytes": 123,
                "sha256": "1" * 64,
                "readback_verified": True,
                "complete": True,
            },
            "daily_secondary": {
                "kind": "export",
                "target_sha256": BACKUP_TARGET,
                "completed_at": "2026-09-02T01:30:00+00:00",
                "reference": "onedrive:CostFlow/daily/current.dump",
                "bytes": 456,
                "sha256": "2" * 64,
                "readback_verified": True,
                "complete": True,
            },
        },
        "images": {
            "current": [CURRENT],
            "rollback": [ROLLBACK],
            "installed": [CURRENT, ROLLBACK],
        },
        "service_images": {"business_api": CURRENT},
        "rollback_service_images": {"business_api": ROLLBACK},
        "ready": True,
    })


@pytest.mark.parametrize("case", ["valid", "wrong-caller", "missing-operation",
    "insufficient-free", "insufficient-reserve", "insufficient-after", "usage",
    "candidate", "stale-backup", "wrong-target"])
def test_floor_capacity_is_bounded_and_cannot_authorize_deployment(case):
    payload = _payload()
    payload.update(operation="version_floor", root_free_bytes=13 * 1024**3,
                   root_usage_percent=67, projected_deploy_bytes=1024**3,
                   projected_post_deploy_free_bytes=12 * 1024**3)
    operation = "version_floor"
    candidates = []
    if case == "wrong-caller":
        operation = "deployment"
    elif case == "missing-operation":
        payload.pop("operation")
    elif case == "insufficient-free":
        payload["root_free_bytes"] -= 1
        payload["projected_post_deploy_free_bytes"] -= 1
    elif case == "insufficient-reserve":
        payload["projected_deploy_bytes"] -= 1
        payload["projected_post_deploy_free_bytes"] += 1
    elif case == "insufficient-after":
        payload["projected_deploy_bytes"] += 1
        payload["projected_post_deploy_free_bytes"] -= 1
    elif case == "usage":
        payload["root_usage_percent"] = 68
    elif case == "candidate":
        candidates = [CANDIDATE]
        payload["images"]["candidate"] = candidates
        payload["images"]["installed"].append(CANDIDATE)
    elif case == "stale-backup":
        payload["backups"]["hourly"]["completed_at"] = "2026-09-02T05:00:00+00:00"
    elif case == "wrong-target":
        payload["backups"]["hourly"]["target_sha256"] = "8" * 64

    def validate():
        return validate_production_deploy_gate(payload,
            expected_current_image_ids=[CURRENT], expected_rollback_image_ids=[ROLLBACK],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            expected_candidate_image_ids=candidates, expected_operation=operation, now=NOW)

    if case == "valid":
        assert validate()["operation"] == "version_floor"
        # Relabeling as deployment still cannot lower the deployment thresholds.
        payload["operation"] = operation = "deployment"
        with pytest.raises(ValueError):
            validate()
    else:
        with pytest.raises(ValueError):
            validate()


def test_gate_accepts_fresh_exact_disk_backup_and_image_evidence() -> None:
    result = validate_production_deploy_gate(
        _payload(),
        expected_current_image_ids=[CURRENT],
        expected_rollback_image_ids=[ROLLBACK],
        required_service_images={"business_api": CURRENT},
        required_rollback_service_images={"business_api": ROLLBACK},
        expected_backup_target_sha256=BACKUP_TARGET,
        now=NOW,
    )

    assert result["ready"] is True
    assert result["images"]["installed"] == [CURRENT, ROLLBACK]


def test_gate_accepts_separate_current_rollback_and_approved_candidate() -> None:
    payload = _payload()
    payload["images"]["candidate"] = [CANDIDATE]
    payload["images"]["installed"].append(CANDIDATE)
    payload["capacity"]["artifacts"]["candidate"]["image_id"] = CANDIDATE

    result = validate_production_deploy_gate(
        payload,
        expected_current_image_ids=[CURRENT],
        expected_rollback_image_ids=[ROLLBACK],
        expected_candidate_image_ids=[CANDIDATE],
        required_service_images={"business_api": CURRENT},
        required_rollback_service_images={"business_api": ROLLBACK},
        expected_backup_target_sha256=BACKUP_TARGET,
        now=NOW,
    )

    assert result["images"] == {
        "current": [CURRENT],
        "rollback": [ROLLBACK],
        "candidate": [CANDIDATE],
        "installed": [CURRENT, ROLLBACK, CANDIDATE],
    }


@pytest.mark.parametrize(
    "case", ["unapproved", "overlap-current", "overlap-rollback", "missing", "extra", "absent"]
)
def test_gate_rejects_nonexact_or_overlapping_candidate_sets(case: str) -> None:
    payload = _payload()
    payload["images"]["candidate"] = [CANDIDATE]
    payload["images"]["installed"].append(CANDIDATE)
    payload["capacity"]["artifacts"]["candidate"]["image_id"] = CANDIDATE
    expected_candidates = [CANDIDATE]
    if case == "unapproved":
        expected_candidates = []
    elif case in {"overlap-current", "overlap-rollback"}:
        candidate = CURRENT if case == "overlap-current" else ROLLBACK
        payload["images"]["candidate"] = [candidate]
        payload["images"]["installed"] = [CURRENT, ROLLBACK]
        payload["capacity"]["artifacts"]["candidate"]["image_id"] = candidate
        expected_candidates = [candidate]
    elif case == "missing":
        payload["images"]["installed"].remove(CANDIDATE)
    elif case == "extra":
        payload["images"]["installed"].append("sha256:" + "d" * 64)
    elif case == "absent":
        payload["images"].pop("candidate")

    with pytest.raises(ValueError):
        validate_production_deploy_gate(
            payload,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=[ROLLBACK],
            expected_candidate_image_ids=expected_candidates,
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )


def test_gate_accepts_verified_provider_backup_record_without_dump_hash() -> None:
    payload = _payload()
    payload["backups"]["hourly"] = {
        "kind": "provider_record",
        "target_sha256": BACKUP_TARGET,
        "completed_at": "2026-09-02T07:00:00+00:00",
        "reference": "tencent:backup/snapshot-123",
        "provider": "tencent-cloud",
        "backup_id": "snapshot-123",
        "provider_verified": True,
        "complete": True,
    }

    with_capacity(payload)

    result = validate_production_deploy_gate(
        payload,
        expected_current_image_ids=[CURRENT],
        expected_rollback_image_ids=[ROLLBACK],
        required_service_images={"business_api": CURRENT},
        required_rollback_service_images={"business_api": ROLLBACK},
        expected_backup_target_sha256=BACKUP_TARGET,
        now=NOW,
    )
    assert result["backups"]["hourly"]["kind"] == "provider_record"


def test_gate_rejects_backup_for_a_different_production_target() -> None:
    payload = _payload()
    payload["backups"]["hourly"]["target_sha256"] = "8" * 64

    with pytest.raises(ValueError, match="approved production target"):
        validate_production_deploy_gate(
            payload,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=[ROLLBACK],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("root_free_bytes", 14 * 1024**3, "root filesystem"),
        ("root_usage_percent", 101, "root filesystem"),
        ("projected_post_deploy_free_bytes", 11 * 1024**3, "inconsistent"),
        ("backup_dir_bytes", 4 * 1024**3, "exceeds 3 GiB"),
    ],
)
def test_gate_rejects_storage_failures(field: str, value: int, message: str) -> None:
    payload = _payload()
    payload[field] = value
    with pytest.raises(ValueError, match=message):
        validate_production_deploy_gate(
            payload,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=[ROLLBACK],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )


def test_gate_rejects_stale_backup_and_wrong_rollback() -> None:
    payload = _payload()
    payload["backups"]["hourly"]["completed_at"] = "2026-09-02T05:00:00+00:00"
    with pytest.raises(ValueError, match="hourly evidence is stale"):
        validate_production_deploy_gate(
            payload,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=[ROLLBACK],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )

    payload = _payload()
    with pytest.raises(ValueError, match="does not match approval"):
        validate_production_deploy_gate(
            payload,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=["sha256:" + "c" * 64],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )


def test_loader_binds_exact_evidence_bytes(tmp_path: Path) -> None:
    path = tmp_path / "gate.json"
    path.write_text(json.dumps(_payload()), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    result = load_production_deploy_gate(
        path,
        expected_sha256=digest,
        expected_current_image_ids=[CURRENT],
        expected_rollback_image_ids=[ROLLBACK],
        required_service_images={"business_api": CURRENT},
        required_rollback_service_images={"business_api": ROLLBACK},
        expected_backup_target_sha256=BACKUP_TARGET,
        now=NOW,
    )
    assert result["sha256"] == digest

    with pytest.raises(ValueError, match="do not match approved"):
        load_production_deploy_gate(
            path,
            expected_sha256="d" * 64,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=[ROLLBACK],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )


def _resample(payload, *, available=None, used=None, stage=None):
    """Synthetic observation only, never a receipt accepted for deployment."""
    from production_capacity_fixture import fingerprint
    sample, budget = payload["filesystem"], payload["capacity"]
    if available is not None:
        sample["available_bytes"] = sample["free_bytes"] = available
        sample["used_bytes"] = sample["total_bytes"] - available if used is None else used
        sample["total_bytes"] = sample["used_bytes"] + sample["free_bytes"]
    if stage is not None:
        payload["sample_stage"] = sample["stage"] = budget["stage"] = stage
        budget["allowances"]["docker_metadata_bytes"] = 0 if stage == "before_switch" else 100
        for role, item in budget["artifacts"].items():
            item["archive_present"] = stage != "before_stage"
            item["image_present"] = stage == "before_switch" or (role == "recovery" and stage == "before_candidate_load")
        # This is the full hypothetical installed snapshot for this phase, not
        # a production image filter. Keep an unrelated infrastructure identity.
        payload["images"]["installed"] = ["sha256:" + "d" * 64] + [
            item["image_id"] for item in budget["artifacts"].values() if item["image_present"]]
    archives = sum(i["archive_allocated_bytes"] for i in budget["artifacts"].values() if not i["archive_present"])
    layers = sum(i["new_layer_bytes"] for i in budget["artifacts"].values() if not i["image_present"])
    temporary = max((i["load_temporary_bytes"] for i in budget["artifacts"].values() if not i["image_present"]), default=0)
    budget["remaining_peak_bytes"] = archives + layers + temporary + sum(budget["allowances"].values())
    budget["sample_sha256"] = fingerprint(sample)
    payload.update(root_total_bytes=sample["total_bytes"], root_free_bytes=sample["available_bytes"],
                   projected_deploy_bytes=budget["remaining_peak_bytes"],
                   projected_post_deploy_free_bytes=sample["available_bytes"]-budget["remaining_peak_bytes"])
    denominator = sample["used_bytes"] + sample["available_bytes"]
    payload["root_usage_percent"] = (sample["used_bytes"]*100+denominator-1)//denominator
    return payload


def test_remaining_peak_exact_12gib_passes_and_one_byte_short_fails():
    payload = _resample(_payload(), available=14 * 1024**3)
    result = validate_remaining_capacity(payload, now=NOW)
    assert result["remaining_peak_bytes"] == 2 * 1024**3
    assert payload["projected_post_deploy_free_bytes"] == 12 * 1024**3
    _resample(payload, available=14 * 1024**3 - 1)
    with pytest.raises(ValueError, match="less than 12 GiB"):
        validate_remaining_capacity(payload, now=NOW)


@pytest.mark.parametrize("stage", ["before_stage", "before_recovery_load", "before_candidate_load", "before_switch"])
def test_restored_archive_and_image_presence_requires_bound_candidate_and_full_reserve(stage):
    payload = _resample(_payload(), stage=stage)
    candidate = "sha256:" + "7" * 64
    payload["verified_incumbent_recovery_config_id"] = CURRENT
    payload["images"]["installed"] = [CURRENT, candidate]
    for role, image in (("recovery", CURRENT), ("candidate", candidate)):
        payload["capacity"]["artifacts"][role].update(image_id=image, archive_present=True, image_present=True)
    projected = sum(payload["capacity"]["allowances"].values())
    floor = 12 * 1024**3
    _resample(payload, available=floor + projected)
    bound = dict(now=NOW, expected_incumbent_recovery=CURRENT, restored_candidate=candidate)
    assert validate_remaining_capacity(payload, **bound)["remaining_peak_bytes"] == projected
    if stage != "before_switch":
        with pytest.raises(ValueError, match="presence conflicts"):
            validate_remaining_capacity(payload, now=NOW, expected_incumbent_recovery=CURRENT)
    with pytest.raises(ValueError, match="installed candidate"):
        validate_remaining_capacity(payload, **{**bound, "restored_candidate": CURRENT})
    _resample(payload, available=floor + projected - 1)
    with pytest.raises(ValueError, match="less than 12 GiB"):
        validate_remaining_capacity(payload, **bound)


def test_percent_is_warning_not_capacity_approval_or_required_paid_expansion():
    payload = _resample(_payload(), available=14 * 1024**3, used=28 * 1024**3)
    assert payload["root_usage_percent"] == 67
    assert validate_remaining_capacity(payload, now=NOW)["warnings"]
    _resample(payload, available=13 * 1024**3, used=1024**3)
    assert payload["root_usage_percent"] < 10
    with pytest.raises(ValueError, match="less than 12 GiB"):
        validate_remaining_capacity(payload, now=NOW)


def test_reserved_blocks_are_not_available_and_df_uses_used_plus_available():
    from production_capacity_fixture import fingerprint
    payload = _resample(_payload(), available=14 * 1024**3)
    payload["filesystem"]["free_bytes"] += 2 * 1024**3
    payload["filesystem"]["total_bytes"] += 2 * 1024**3
    payload["root_total_bytes"] += 2 * 1024**3
    payload["capacity"]["sample_sha256"] = fingerprint(payload["filesystem"])
    assert validate_remaining_capacity(payload, now=NOW)["remaining_peak_bytes"] == 2 * 1024**3
    payload["root_free_bytes"] += 2 * 1024**3
    with pytest.raises(ValueError, match="free/available"):
        validate_remaining_capacity(payload, now=NOW)


@pytest.mark.parametrize("stage,additional", [("before_stage", 1000), ("before_recovery_load", 800),
    ("before_candidate_load", 600), ("before_switch", 0)])
def test_already_present_archives_and_layers_are_not_double_charged(stage, additional):
    payload = _resample(_payload(), stage=stage)
    assert validate_remaining_capacity(payload, now=NOW)["remaining_peak_bytes"] == 2 * 1024**3 + additional


@pytest.mark.parametrize("case", ["missing", "mount", "path-mount", "stage", "sample-time", "stale",
    "sample-hash", "inventory", "measurement", "review", "import-order", "artifact-hash", "artifact-missing",
    "phase-present", "remaining", "negative", "bool", "overflow", "growth-missing", "growth-zero",
    "backup-missing", "backup-needed", "backup-reference", "backup-unverified", "state",
    "lock-missing", "lock-path", "lock-after-sample", "reserved", "total", "loaded-image",
    "secondary-window", "secondary-active", "secondary-check", "secondary-overlap", "secondary-duration",
    "backup-selection", "backup-unselected-proof"])
def test_remaining_peak_refuses_incomplete_inconsistent_stale_or_unaccounted_inputs(case):
    from production_capacity_fixture import fingerprint
    payload = _payload()
    budget, sample = payload["capacity"], payload["filesystem"]
    if case == "backup-selection":
        del budget["recovery_backup"]
    if case == "backup-unselected-proof":
        budget["recovery_backup"] = "daily_secondary"
    if case == "secondary-window":
        del budget["independent_backup_window"]
    if case == "secondary-active":
        budget["independent_backup_window"]["process_active"] = True
    if case == "secondary-check":
        budget["independent_backup_window"]["process_checked_at"] = "2026-09-02T07:00:00+00:00"
    if case == "secondary-overlap":
        budget["independent_backup_window"]["next_start_at"] = "2026-09-02T08:01:00+00:00"
    if case == "secondary-duration":
        budget["independent_backup_window"]["remaining_worst_case_seconds"] = 3600
    if case == "missing":
        del payload["capacity"]
    if case == "mount":
        budget["filesystem_id"] = "0" * 64
    if case == "path-mount":
        sample["path_filesystems"]["docker"] = "0" * 64
    if case == "stage":
        budget["stage"] = "before_stage"
    if case == "sample-time":
        sample["captured_at"] = "2026-09-02T07:56:00+00:00"
    if case == "stale":
        payload["captured_at"] = sample["captured_at"] = budget["captured_at"] = "2026-09-02T07:00:00+00:00"
        budget["sample_sha256"] = fingerprint(sample)
    if case == "sample-hash":
        budget["sample_sha256"] = "0" * 64
    if case in ("inventory", "measurement", "review"):
        del budget[{"inventory": "inventory_sha256", "measurement": "measurement_evidence_sha256", "review": "assumptions_review_sha256"}[case]]
    if case == "import-order":
        budget["load_order"].reverse()
    if case == "artifact-hash":
        budget["artifacts"]["candidate"]["archive_sha256"] = "unknown"
    if case == "artifact-missing":
        del budget["artifacts"]["recovery"]
    if case == "loaded-image":
        budget["artifacts"]["candidate"]["image_id"] = "sha256:" + "f" * 64
    if case == "phase-present":
        budget["artifacts"]["recovery"]["image_present"] = False
    if case == "remaining":
        budget["remaining_peak_bytes"] += 1
    if case in ("negative", "bool", "overflow"):
        budget["allowances"]["runtime_growth_bytes"] = {"negative": -1, "bool": True, "overflow": 2**63}[case]
    if case == "growth-missing":
        del budget["allowances"]["runtime_growth_bytes"]
    if case == "growth-zero":
        budget["allowances"]["runtime_growth_bytes"] = 0
    if case == "backup-missing":
        del budget["backup_coverage"]["hourly"]
    if case == "backup-needed":
        budget["allowances"]["new_backup_bytes"] = 1
    if case == "backup-reference":
        budget["backup_coverage"]["hourly"]["backup_sha256"] = "0" * 64
    if case == "backup-unverified":
        budget["backup_coverage"]["hourly"]["readback_verified"] = False
    if case == "state":
        payload["required_state_sha256"] = "0" * 64
    if case == "lock-missing":
        del budget["lock"]
    if case == "lock-path":
        budget["lock"]["path"] = "/other.lock"
    if case == "lock-after-sample":
        budget["lock"]["acquired_at"] = "2026-09-02T07:56:00+00:00"
    if case == "reserved":
        sample["available_bytes"] = sample["free_bytes"] + 1
        budget["sample_sha256"] = fingerprint(sample)
    if case == "total":
        sample["total_bytes"] += 1
        budget["sample_sha256"] = fingerprint(sample)
    with pytest.raises(ValueError):
        validate_remaining_capacity(payload, now=NOW)


def test_only_selected_recovery_backup_needs_latest_state_coverage():
    payload = _payload()
    # A normal older secondary still obeys its original 26-hour validity rule;
    # only the selected accepted hourly backup proves the latest required state.
    assert set(payload["capacity"]["backup_coverage"]) == {"hourly"}
    result = validate_production_deploy_gate(
        payload, expected_current_image_ids=[CURRENT], expected_rollback_image_ids=[ROLLBACK],
        required_service_images={"business_api": CURRENT},
        required_rollback_service_images={"business_api": ROLLBACK},
        expected_backup_target_sha256=BACKUP_TARGET, now=NOW)
    assert result["backups"]["daily_secondary"]["completed_at"] == "2026-09-02T01:30:00+00:00"


def _retained_case():
    from production_capacity_fixture import fingerprint
    payload = _payload()
    retained = ["sha256:" + "d" * 64, "sha256:" + "e" * 64]
    payload["images"]["retained"] = retained[:]
    payload["images"]["installed"].extend(retained)
    approval = {"schema": "costflow.retained_image_approval.v1",
        "scope": "retain-only-not-rollback", "source_inventory_sha256": "f" * 64,
        "review_reference": "synthetic independent review, not an operational approval",
        "images": [{"image_id": image, "category": category, "rollback_eligible": False,
                    "reason": "Keep unchanged; no deletion or recovery eligibility granted"}
                   for image, category in zip(retained, ("historical", "stopped-service"), strict=True)]}
    kwargs = dict(expected_current_image_ids=[CURRENT], expected_rollback_image_ids=[ROLLBACK],
                  required_service_images={"business_api": CURRENT},
                  required_rollback_service_images={"business_api": ROLLBACK},
                  expected_backup_target_sha256=BACKUP_TARGET, now=NOW,
                  expected_retained_image_ids=retained, retained_approval=approval,
                  expected_retained_approval_sha256=fingerprint(approval))
    return payload, kwargs


def test_retained_history_and_stopped_services_remain_installed_without_rollback_eligibility():
    payload, kwargs = _retained_case()
    result = validate_production_deploy_gate(payload, **kwargs)
    assert result["images"]["installed"] == sorted(payload["images"]["installed"])
    assert result["images"]["rollback"] == [ROLLBACK]
    assert result["images"]["retained"] == kwargs["expected_retained_image_ids"]


@pytest.mark.parametrize("role,wrong_role", [
    ("candidate", "retained"), ("recovery", "retained"),
    ("candidate", "rollback"), ("recovery", "current"),
])
def test_capacity_artifacts_cannot_borrow_another_approved_image_role(role, wrong_role):
    payload, kwargs = _retained_case()
    payload["capacity"]["artifacts"][role]["image_id"] = payload["images"][wrong_role][0]
    with pytest.raises(ValueError, match="capacity artifacts"):
        validate_production_deploy_gate(payload, **kwargs)


def test_successor_capacity_artifact_cannot_use_the_old_current_image():
    payload, kwargs = _retained_case()
    successor = "sha256:" + "f" * 64
    payload["images"]["candidate"] = [successor]
    payload["images"]["installed"].append(successor)
    kwargs["expected_candidate_image_ids"] = [successor]
    with pytest.raises(ValueError, match="capacity artifacts"):
        validate_production_deploy_gate(payload, **kwargs)
    payload["capacity"]["artifacts"]["candidate"]["image_id"] = successor
    assert validate_production_deploy_gate(payload, **kwargs)["ready"] is True


def test_fresh_phase_sample_accepts_an_uninterrupted_lock_older_than_ten_minutes():
    payload = _payload()
    payload["capacity"]["lock"]["acquired_at"] = "2026-09-02T07:49:00+00:00"
    assert validate_remaining_capacity(payload, now=NOW)["stage"] == "before_switch"


def test_lock_acquisition_cannot_be_in_the_future_even_with_sample_clock_tolerance():
    from production_capacity_fixture import fingerprint
    payload = _payload()
    captured = "2026-09-02T08:00:30+00:00"
    payload["captured_at"] = payload["filesystem"]["captured_at"] = captured
    budget = payload["capacity"]
    budget["captured_at"] = captured
    budget["sample_sha256"] = fingerprint(payload["filesystem"])
    budget["independent_backup_window"]["process_checked_at"] = captured
    budget["lock"]["acquired_at"] = "2026-09-02T08:00:01+00:00"
    with pytest.raises(ValueError, match="production lock acquisition"):
        validate_remaining_capacity(payload, now=NOW)


@pytest.mark.parametrize("case", ["unapproved", "missing-approval", "hash", "scope", "missing-retained",
    "omitted-installed", "extra-installed", "overlap-current", "overlap-rollback", "role-invention",
    "rollback-claim", "rollback-service", "partial-approval", "floor"])
def test_retained_cannot_hide_missing_inventory_overlap_or_unauthorized_role_changes(case):
    payload, kwargs = _retained_case()
    if case == "unapproved":
        kwargs.update(expected_retained_image_ids=(), retained_approval=None, expected_retained_approval_sha256="")
    if case == "missing-approval":
        kwargs["retained_approval"] = None
    if case == "hash":
        kwargs["expected_retained_approval_sha256"] = "0" * 64
    if case == "scope":
        kwargs["retained_approval"]["scope"] = "current"
    if case == "missing-retained":
        payload["images"].pop("retained")
    if case == "omitted-installed":
        payload["images"]["installed"].pop()
    if case == "extra-installed":
        payload["images"]["installed"].append("sha256:" + "f" * 64)
    if case == "overlap-current":
        payload["images"]["current"].append(payload["images"]["retained"][0])
        kwargs["expected_current_image_ids"] = payload["images"]["current"]
    if case == "overlap-rollback":
        payload["images"]["rollback"].append(payload["images"]["retained"][0])
        kwargs["expected_rollback_image_ids"] = payload["images"]["rollback"]
    if case == "role-invention":
        kwargs["retained_approval"]["images"][0]["category"] = "verified-rollback"
    if case == "rollback-claim":
        kwargs["retained_approval"]["images"][0]["rollback_eligible"] = True
    if case == "rollback-service":
        payload["rollback_service_images"]["business_api"] = payload["images"]["retained"][0]
        kwargs["required_rollback_service_images"] = payload["rollback_service_images"]
    if case == "partial-approval":
        kwargs["retained_approval"]["images"].pop()
    if case == "floor":
        payload["operation"] = kwargs["expected_operation"] = "version_floor"
    with pytest.raises(ValueError):
        validate_production_deploy_gate(payload, **kwargs)


def test_loader_requires_separate_exact_retained_approval_file(tmp_path):
    payload, kwargs = _retained_case()
    approval_path = tmp_path / "synthetic-retention-review.json"
    approval_path.write_text(json.dumps(kwargs.pop("retained_approval")), encoding="utf-8")
    kwargs["expected_retained_approval_sha256"] = hashlib.sha256(approval_path.read_bytes()).hexdigest()
    gate_path = tmp_path / "synthetic-gate.json"
    gate_path.write_text(json.dumps(payload), encoding="utf-8")
    gate_hash = hashlib.sha256(gate_path.read_bytes()).hexdigest()
    load_production_deploy_gate(gate_path, expected_sha256=gate_hash,
                               retained_approval_path=approval_path, **kwargs)
    with pytest.raises(ValueError, match="file is missing"):
        load_production_deploy_gate(gate_path, expected_sha256=gate_hash, **kwargs)
    approval_path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="file hash mismatch"):
        load_production_deploy_gate(gate_path, expected_sha256=gate_hash,
                                   retained_approval_path=approval_path, **kwargs)


def test_cli_explicit_retained_review_arguments_reach_loader(monkeypatch, capsys):
    import production_deploy_gate as gate
    calls = []
    monkeypatch.setattr(gate, "load_production_deploy_gate", lambda path, **kwargs:
                        (calls.append((path, kwargs)), {"synthetic_test_only": True})[1])
    retained = "sha256:" + "d" * 64
    assert gate.main(["gate.json", "--expected-sha256", "1" * 64,
        "--expected-current-image-id", CURRENT, "--expected-rollback-image-id", ROLLBACK,
        "--expected-retained-image-id", retained, "--retained-approval", "review.json",
        "--expected-retained-approval-sha256", "2" * 64,
        "--service-image", "business_api=" + CURRENT,
        "--rollback-service-image", "business_api=" + ROLLBACK,
        "--expected-backup-target-sha256", BACKUP_TARGET]) == 0
    assert calls[0][1]["expected_retained_image_ids"] == [retained]
    assert calls[0][1]["retained_approval_path"] == Path("review.json")
    assert calls[0][1]["expected_retained_approval_sha256"] == "2" * 64
    assert calls[0][1]["expected_operation"] == "deployment"
    assert "synthetic_test_only" in capsys.readouterr().out
