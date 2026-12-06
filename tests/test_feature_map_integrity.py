from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEATURE_MAP_PATH = ROOT / "docs" / "architecture" / "feature_map.json"

REQUIRED_KEYS = {
    "feature_id",
    "display_name",
    "user_entry",
    "primary_controller",
    "primary_use_case",
    "read_model",
    "repositories",
    "tables",
    "cache_keys",
    "tests",
    "docs",
    "identity_contract",
    "duplicate_paths",
    "cloud_readiness",
    "shipping_authority",
}

ALLOWED_DUPLICATE_STATUSES = {
    "keep_primary",
    "legacy_pending_removal",
    "retired",
    "test_only",
    "blocked_do_not_touch",
}

ALLOWED_CLOUD_READINESS = {"ready", "partial", "blocked"}

SHIPPING_AUTHORITIES = {
    "postgresql_api_only",
    "verified_snapshot_client",
    "local_private_allowlist",
    "retired_local_architecture",
}


def _load_feature_map() -> list[dict]:
    with FEATURE_MAP_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def test_feature_map_entries_are_complete() -> None:
    data = _load_feature_map()
    assert len(data) >= 18
    for entry in data:
        assert REQUIRED_KEYS.issubset(entry)
        assert str(entry["feature_id"]).strip()
        assert str(entry["display_name"]).strip()
        assert str(entry["user_entry"]).strip()
        assert str(entry["primary_controller"]).strip()
        assert str(entry["primary_use_case"]).strip()
        assert str(entry["read_model"]).strip()
        assert entry["repositories"]
        assert entry["tables"]
        assert entry["tests"]
        assert entry["docs"]
        assert isinstance(entry["identity_contract"], dict)
        assert isinstance(entry["duplicate_paths"], list)
        assert entry["cloud_readiness"] in ALLOWED_CLOUD_READINESS
        authority = entry["shipping_authority"].partition(";")[0].strip()
        assert authority in SHIPPING_AUTHORITIES, (entry["feature_id"], authority)


def test_feature_ids_are_unique() -> None:
    data = _load_feature_map()
    ids = [entry["feature_id"] for entry in data]
    assert len(ids) == len(set(ids))


def test_primary_entries_are_non_empty() -> None:
    data = _load_feature_map()
    for entry in data:
        for key in ("primary_controller", "primary_use_case", "read_model"):
            assert ":" in entry[key]
            assert entry[key].split(":", 1)[0]
            assert entry[key].split(":", 1)[1]


def test_project_and_vendor_identity_contracts_lock_decoupling() -> None:
    feature_map = {entry["feature_id"]: entry for entry in _load_feature_map()}
    project_contract = feature_map["project_master"]["identity_contract"]
    vendor_contract = feature_map["vendor_master"]["identity_contract"]
    assert "hidden technical UID" in project_contract["project_uid"]
    assert "display only" in project_contract["project_number"]
    assert "business identity" in project_contract["project_name"]
    assert "hidden technical UID" in vendor_contract["vendor_uid"]
    assert "display only" in vendor_contract["vendor_number"]
    assert "business identity" in vendor_contract["vendor_name"]


def test_duplicate_paths_use_known_statuses() -> None:
    for entry in _load_feature_map():
        for path_entry in entry["duplicate_paths"]:
            assert path_entry["status"] in ALLOWED_DUPLICATE_STATUSES
            assert str(path_entry["entry"]).strip()


def test_feature_map_references_real_tests_and_docs() -> None:
    for entry in _load_feature_map():
        for relative_path in entry["tests"] + entry["docs"]:
            assert (ROOT / relative_path).exists(), relative_path
