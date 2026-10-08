"""Independent review regressions: history metadata and legacy split inputs."""
import json
from decimal import Decimal

import pytest
from psycopg.types.json import Jsonb

from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move, _split_history

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


def test_amount_undo_publishes_actual_occ_current_value(postgres_dsn):
    async def scenario(repository, user, edit, state):
        await edit("split_amount", "150", 1)
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        row, _ = await state()
        assert Decimal(row["split_amount"]) == 100
        async with repository._pool.connection() as conn:
            revision = await (await conn.execute("select current_value from business_revisions where entity_type='split_row' and entity_id='history-split-0'")).fetchone()
        assert Decimal(str(revision["current_value"])) == 100
        from business_api.repository import RevisionConflict
        with pytest.raises(RevisionConflict) as conflict:
            await edit("split_amount", "999", 1)
        assert Decimal(str(conflict.value.current_value)) == 100
    _run_async(_split_history(postgres_dsn, scenario=scenario))


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("field,value", [("split_amount", "150"), ("recognized_cost_code", "02-00-0000"), ("recognized_project_name", "Other History")])
def test_legacy_typed_history_without_amount_provenance_remains_reversible(postgres_dsn, field, value, mixed):
    async def scenario(repository, user, edit, state):
        if field == "recognized_project_name":
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','history-other','Other History')")
        await edit(field, value, 1)
        # Reconstruct the exact old stored effect schema; do not relax guards.
        async with repository._pool.connection() as conn:
            stored = await (await conn.execute("select actions from business_edit_history where org_id=%s and user_id=%s", (user.org_id, user.user_id))).fetchone()
            actions = stored["actions"]
            for action in actions:
                for effect in action["effects"]:
                    if "leaf_overrides_json" in effect["target"]["fields"]:
                        effect["target"]["fields"].remove("leaf_overrides_json")
                    for side in ("before", "after"):
                        if effect[side] is not None:
                            effect[side].pop("leaf_overrides_json", None)
            await conn.execute("update business_edit_history set actions=%s where org_id=%s and user_id=%s", (Jsonb(actions), user.org_id, user.user_id))
            await conn.execute("update split_rows set leaf_overrides_json='{}' where row_id='history-split-0'")
        if mixed:
            await edit("remark", "new-version note", 2)
        for direction in ("undo", "redo", "undo"):
            history = await repository.edit_history(user=user)
            moved = await _move(repository, user, direction=direction, target=history[direction][-1]["action_id"], revision=history["revision"])
            assert not moved["history"][direction]
            row, _ = await state()
            overrides = json.loads(row["leaf_overrides_json"])
            assert "__split_amount_manual_v1" not in overrides
            if mixed:
                assert overrides.get("remark") == ("new-version note" if direction == "redo" else None)
            expected = value if direction == "redo" else {"split_amount": "100", "recognized_cost_code": "01-00-0000", "recognized_project_name": "History project"}[field]
            assert (Decimal(row[field]) == Decimal(expected)) if field == "split_amount" else row[field] == expected
    _run_async(_split_history(postgres_dsn, scenario=scenario))



def test_same_value_amount_intent_undo_redo_restores_provenance(postgres_dsn):
    async def scenario(repository, user, edit, state):
        await edit("remark", "keep note", 1)
        row, _ = await state()
        assert json.loads(row["leaf_overrides_json"])["__split_amount_manual_v1"] is False
        await edit("split_amount", "100", 2)
        row, _ = await state()
        assert json.loads(row["leaf_overrides_json"])["__split_amount_manual_v1"] is True
        for direction, manual in (("undo", False), ("redo", True)):
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction=direction, target=history[direction][0]["action_id"], revision=history["revision"])
            row, _ = await state()
            assert Decimal(row["split_amount"]) == 100
            assert json.loads(row["leaf_overrides_json"])["__split_amount_manual_v1"] is manual
            assert json.loads(row["leaf_overrides_json"])["remark"] == "keep note"
    _run_async(_split_history(postgres_dsn, scenario=scenario))
