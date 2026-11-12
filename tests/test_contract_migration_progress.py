"""Synthetic observations only; no SQL, Docker, production or acceptance."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from phase9_business_api_deploy import _source_contract_preparation  # noqa: E402
from single_lock_release import ContractMigrationProgress  # noqa: E402


class Owner:
    owned = True

    def assert_owned(self):
        if not self.owned:
            raise RuntimeError("lock lost")


def started():
    progress = ContractMigrationProgress(_source_contract_preparation())
    progress.preflight(Owner())
    progress.migration_started()
    return progress


@pytest.mark.parametrize("outcome", ["unknown", "partial_091", "foreign_093", "timeout"])
def test_uncertain_migration_cannot_switch_retry_or_recover(outcome):
    progress = started()
    progress.migration_readback(outcome)
    assert progress.state == "uncertain_migration"
    with pytest.raises(RuntimeError):
        progress.candidate_started()
    with pytest.raises(RuntimeError):
        progress.migration_started()
    with pytest.raises(RuntimeError):
        progress.recovery_readback(old_image_ready=True, exact_091_092_retained=True)
    progress.migration_readback("exact_baseline")
    assert progress.state == "aborted_baseline_retained"


def test_readback_not_retry_resolves_committed_lost_response():
    progress = started()
    progress.migration_readback("unknown")
    progress.migration_readback("exact_091_092")
    progress.candidate_started()
    progress.candidate_readback("exact_candidate_ready")
    assert progress.state == "candidate_observed"


def test_recovery_preserves_additive_schema_and_original_journal():
    progress = started()
    progress.migration_readback("exact_091_092")
    progress.candidate_started()
    progress.candidate_readback("confirmed_failed")
    progress.recovery_readback(old_image_ready=True, exact_091_092_retained=True)
    assert progress.state == "recovery_observed"


def test_down_migration_cannot_count_as_recovery():
    progress = started()
    progress.migration_readback("exact_091_092")
    progress.candidate_started()
    progress.candidate_readback("confirmed_failed")
    progress.recovery_readback(old_image_ready=True, exact_091_092_retained=False)
    assert progress.state == "recovery_incomplete"


def test_uncertain_candidate_cannot_race_recovery():
    progress = started()
    progress.migration_readback("exact_091_092")
    progress.candidate_started()
    progress.candidate_readback("lost_response")
    with pytest.raises(RuntimeError):
        progress.recovery_readback(old_image_ready=True, exact_091_092_retained=True)
    progress.reconcile_candidate("unknown")
    assert progress.state == "uncertain_candidate"
    progress.reconcile_candidate("confirmed_stopped")
    progress.recovery_readback(old_image_ready=True, exact_091_092_retained=True)
    assert progress.state == "recovery_observed"


def test_every_phase_requires_same_live_owner():
    progress = started()
    progress.owner.owned = False
    with pytest.raises(RuntimeError, match="lock lost"):
        progress.migration_readback("exact_091_092")
    assert progress.state == "migration_outcome_pending"


@pytest.mark.parametrize("fault", ["093", "checksum", "ready", "profile"])
def test_state_machine_rejects_other_packages_and_fake_acceptance(fault):
    package = _source_contract_preparation()
    if fault == "093":
        package["migrations"].append({"version": "093"})
    elif fault == "checksum":
        package["migrations"][0]["ledger_sha256"] = "0" * 64
    elif fault == "ready":
        package["ready"] = True
    else:
        package["profile"] = "arbitrary-migrations"
    with pytest.raises(ValueError):
        ContractMigrationProgress(package)
