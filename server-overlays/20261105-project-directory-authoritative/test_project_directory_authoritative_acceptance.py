"""Focused acceptance of authoritative members without historical adoption."""
from __future__ import annotations

import asyncio
import copy
import sys
import types
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

WORKSPACE = Path(__file__).resolve().parents[2]
BASE = WORKSPACE / "payment-speed-native-source"
sys.path.insert(0, str(BASE))
package = types.ModuleType("business_api")
package.__package__ = "business_api"
package.__path__ = [str(Path(__file__).parent / "business_api"), str(BASE / "business_api")]
sys.modules["business_api"] = package

from business_api import api_entity_bindings
from business_api.api_project_directory_publication import ApiProjectDirectoryPublication
from business_api.api_source_staging import digest


class Cursor:
    def __init__(self, bindings=()):
        self.bindings = list(bindings)

    async def execute(self, sql, args=()):
        assert sql.lstrip().lower().startswith("select ")

    async def fetchall(self):
        return copy.deepcopy(self.bindings)


def member(source_id="new-project", name="2 Euclid Ave, Atherton, CA 94027", parent=""):
    return {"identity": ["synthetic", "region", "doc", "sheet", "project-id:" + source_id],
            "values": {"project_name": name, "project_number": "S0398"},
            "parent_source_id": parent}


def master(uid, name):
    return {"project_id": uid, "project_name": name, "project_number": "B001",
            "revision": 7, "is_deleted": False, "raw_json": {"manual_project": "retained"}}


def select(rows, masters, bindings=()):
    return asyncio.run(ApiProjectDirectoryPublication(None)._directory_selection(
        Cursor(bindings), user=SimpleNamespace(org_id="local"),
        payload={"source_version": "a" * 64}, rows=rows, masters=masters, head=None))


@pytest.fixture(autouse=True)
def no_legacy_identity(monkeypatch):
    monkeypatch.setattr(api_entity_bindings, "inspect_project_source_identity", AsyncMock(return_value=None))


def test_unmatched_authoritative_member_is_new_and_preserves_old_master():
    row = member()
    masters = {"old-uid": master("old-uid", "10690 Santa Lucia Rd")}
    original = copy.deepcopy(masters)
    accepted, plan, pending = select([row], masters)
    assert accepted == [row]
    assert pending == []
    assert plan == {"source_version": "a" * 64, "entries": [{"identity": row["identity"], "new": True}]}
    assert masters == original
    assert select([row], masters) == (accepted, plan, pending)


def test_unmatched_member_uses_distinct_stable_identity_not_old_uid():
    rows = [member("one"), member("two", "556 Molucca Ter, Sunnyvale, CA 94089")]
    accepted, plan, pending = select(rows, {"old-uid": master("old-uid", "10690 Santa Lucia Rd")})
    assert accepted == rows and not pending
    ids = {str(uuid.uuid5(uuid.NAMESPACE_URL, f"costflow:local:project_master:{digest(e['identity'])}"))
           for e in plan["entries"]}
    assert len(ids) == 2 and "old-uid" not in ids
    publisher = ApiProjectDirectoryPublication(None, initial_bindings=plan)
    assert asyncio.run(publisher._initial_adoptions(Cursor(), {"source_version": "a" * 64}, rows,
                                                   existing_project_ids={"old-uid"})) == {}


def test_new_parent_and_generic_child_get_separate_members():
    parent = member("parent", "123 New Avenue")
    child = member("child", "Horizontal", "parent")
    accepted, plan, pending = select([child, parent], {"old-child": master("old-child", "Horizontal")})
    assert accepted == [child, parent] and not pending
    assert all(e.get("new") is True and "adoption" not in e for e in plan["entries"])


def test_unique_proven_old_name_still_adopts_old_uid():
    row = member()
    old = master("old-uid", row["values"]["project_name"])
    accepted, plan, pending = select([row], {"old-uid": old})
    assert accepted == [row] and not pending
    assert plan["entries"][0]["adoption"]["entity_id"] == "old-uid"
    assert "new" not in plan["entries"][0]


def test_multiple_old_candidates_are_not_merged_or_turned_into_new():
    row = member()
    accepted, plan, pending = select([row], {uid: master(uid, row["values"]["project_name"])
                                           for uid in ("old-a", "old-b")})
    assert accepted == [] and plan["entries"] == []
    assert pending[0]["reason"] == "multiple_existing_projects"
    assert {x["project_id"] for x in pending[0]["candidates"]} == {"old-a", "old-b"}


def test_old_uid_occupied_by_other_source_remains_guarded():
    row = member()
    other = member("other")
    binding = {"provider_key": digest(other["identity"]), "provider_identity": other["identity"],
               "entity_id": "old-uid", "aliases": []}
    accepted, plan, pending = select([row], {"old-uid": master("old-uid", row["values"]["project_name"])}, [binding])
    assert accepted == [] and plan["entries"] == []
    assert pending[0]["reason"] == "existing_project_already_bound_to_other_source"


def test_provider_identity_conflict_is_not_relaxed():
    row = member()
    binding = {"provider_key": digest(row["identity"]), "provider_identity": member("wrong")["identity"],
               "entity_id": "old-uid", "aliases": []}
    with pytest.raises(ValueError, match="initial_binding_changed"):
        select([row], {"old-uid": master("old-uid", row["values"]["project_name"])}, [binding])


def test_pending_parent_still_blocks_child_hierarchy():
    parent = member("parent", "Duplicate Avenue")
    child = member("child", "Horizontal", "parent")
    accepted, plan, pending = select([parent, child], {uid: master(uid, "Duplicate Avenue")
                                                     for uid in ("old-a", "old-b")})
    assert accepted == [] and plan["entries"] == []
    assert {x["reason"] for x in pending} == {"multiple_existing_projects", "parent_identity_pending_review"}


def test_new_identity_collision_is_rejected_before_any_write():
    row = member()
    _, plan, _ = select([row], {})
    proposed = str(uuid.uuid5(uuid.NAMESPACE_URL, f"costflow:local:project_master:{digest(row['identity'])}"))
    publisher = ApiProjectDirectoryPublication(None, initial_bindings=plan)
    with pytest.raises(ValueError, match="initial_binding_changed"):
        asyncio.run(publisher._initial_adoptions(Cursor(), {"source_version": "a" * 64}, [row],
                                                existing_project_ids={proposed}))
