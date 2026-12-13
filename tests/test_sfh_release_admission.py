import importlib
from copy import deepcopy

import pytest
from test_production_deploy_gate import NOW, _payload

from scripts import sfh_release_binding as binding

controller = importlib.import_module("image_only_controller")
capacity = importlib.import_module("sfh_capacity_gate")


def test_fixed_sfh_candidate_maps_its_two_resident_recoveries():
    recovery_sources = {name: list(source) for name, source in binding.RECOVERY_SOURCES.items()}
    plan = {
        "operation": binding.OPERATION,
        "migration_free": True,
        "source": list(binding.SOURCE),
        "candidate_image": binding.IMAGE,
        "recovery_images": binding.RECOVERY_IMAGES.copy(),
        "recovery_sources": recovery_sources,
        "artifact_sha256": binding.ARCHIVE_HASHES.copy(),
        "io": {"artifacts": dict.fromkeys(binding.ARCHIVE_HASHES, {})},
    }
    controller.validate_bindings(plan)
    api, worker = binding.RECOVERY_IMAGES
    drift = deepcopy(plan)
    drift["recovery_images"][worker] = drift["recovery_images"][api]
    with pytest.raises(RuntimeError, match="binding mismatch"):
        controller.validate_bindings(drift)
    drift = deepcopy(plan)
    drift["recovery_sources"][api] = drift["recovery_sources"][worker]
    with pytest.raises(RuntimeError, match="binding mismatch"):
        controller.validate_bindings(drift)
    drift = deepcopy(plan)
    drift["operation"] = "deployment"
    with pytest.raises(RuntimeError, match="Candidate binding mismatch"):
        controller.validate_bindings(drift)


@pytest.mark.parametrize("drift", [None, "not-installed", "swapped", "archive-unverified", "layer-charge", "low-reserve"])
def test_resident_recovery_capacity_does_not_double_charge_verified_roles(drift):
    payload = _payload()
    budget = payload["capacity"]
    budget["load_order"] = ["candidate"]
    snapshot = budget["artifacts"]
    raw = snapshot.pop("recovery")
    payload["images"]["installed"] += list(binding.RECOVERY_IMAGES.values())
    for role, image in binding.RECOVERY_IMAGES.items():
        snapshot[role] = {
            **raw, "image_id": image, "archive_present": False,
            "new_layer_bytes": 0, "resident_archive_verified": True,
        }
    api, worker = binding.RECOVERY_IMAGES
    if drift == "not-installed":
        payload["images"]["installed"].remove(binding.RECOVERY_IMAGES[api])
    elif drift == "swapped":
        snapshot[api]["image_id"] = snapshot[worker]["image_id"]
    elif drift == "archive-unverified":
        snapshot[api]["resident_archive_verified"] = False
    elif drift == "layer-charge":
        snapshot[api]["new_layer_bytes"] = 1024
    elif drift == "low-reserve":
        from production_capacity_fixture import fingerprint

        free = 12 * 1024**3 + budget["remaining_peak_bytes"] - 1
        sample = payload["filesystem"]
        sample.update(free_bytes=free, available_bytes=free, used_bytes=sample["total_bytes"] - free)
        budget["sample_sha256"] = fingerprint(sample)
        payload.update(root_free_bytes=free, root_usage_percent=65, projected_post_deploy_free_bytes=12 * 1024**3 - 1)
    if drift:
        with pytest.raises(ValueError):
            capacity.validate_sfh_capacity(payload, now=NOW, resident_recoveries=binding.RECOVERY_IMAGES)
    else:
        result = capacity.validate_sfh_capacity(payload, now=NOW, resident_recoveries=binding.RECOVERY_IMAGES)
        assert result["remaining_peak_bytes"] == budget["allowances"]["runtime_growth_bytes"]
