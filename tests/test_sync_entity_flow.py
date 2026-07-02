"""Realistic two-machine sync drills for Lane A ``cell_state``.

These tests use real SQLite databases, ``CellStateDAO``, ``SyncEngine`` and
``CloudClient``. Only the PostgREST transport is replaced with an in-memory
server so the drills stay offline and cannot touch production data.
"""

from __future__ import annotations

from types import SimpleNamespace

from costflow.db import AuditLogDAO, CellStateDAO, ConflictLogDAO, Database, FlowTransactionDAO
from costflow.services.cloud import CloudClient
from costflow.services.sync_engine import SyncEngine


class _MemoryServer:
    def __init__(self):
        self.tables: dict[str, list[dict]] = {"cell_state": []}

    def seed_cell(self, record_id: int, column: str, value: str, updated_at: float) -> None:
        self.upsert(
            "cell_state",
            [{"record_id": record_id, "column": column, "value": value, "updated_at": updated_at}],
        )

    def upsert(self, table: str, rows: list[dict]) -> None:
        dst = self.tables.setdefault(table, [])
        for row in rows:
            incoming = dict(row)
            if table == "cell_state":
                key = (int(incoming["record_id"]), str(incoming["column"]))
            elif table == "cloud_source_batches":
                key = (str(incoming.get("org_id") or ""), str(incoming.get("source_key") or ""))
            elif table == "cloud_audit_log":
                key = (str(incoming.get("org_id") or ""), str(incoming.get("uid") or ""))
            else:
                key = None
            if key is not None:
                for idx, old in enumerate(dst):
                    if table == "cell_state":
                        old_key = (int(old["record_id"]), str(old["column"]))
                    elif table == "cloud_source_batches":
                        old_key = (str(old.get("org_id") or ""), str(old.get("source_key") or ""))
                    else:
                        old_key = (str(old.get("org_id") or ""), str(old.get("uid") or ""))
                    if old_key == key:
                        dst[idx] = {**old, **incoming}
                        break
                else:
                    dst.append(incoming)
            else:
                dst.append(incoming)

    def select(
        self,
        table: str,
        *,
        gte: tuple[str, float] | None = None,
        eqs: dict[str, object] | None = None,
        orders: list[str] | None = None,
        bounds: tuple[int, int] | None = None,
    ) -> list[dict]:
        rows = [dict(r) for r in self.tables.get(table, [])]
        if gte is not None:
            col, val = gte
            rows = [r for r in rows if float(r.get(col) or 0.0) >= float(val)]
        for col, val in (eqs or {}).items():
            rows = [r for r in rows if r.get(col) == val]
        if orders:
            rows.sort(key=lambda r: tuple(r.get(col) for col in orders))
        if bounds is not None:
            start, end = bounds
            rows = rows[start : end + 1]
        return rows


class _Query:
    def __init__(self, server: _MemoryServer, table: str):
        self.server = server
        self.table = table
        self._upsert_rows: list[dict] | None = None
        self._gte: tuple[str, float] | None = None
        self._eqs: dict[str, object] = {}
        self._orders: list[str] = []
        self._bounds: tuple[int, int] | None = None
        self._limit: int | None = None

    def select(self, *_args, **_kwargs):
        return self

    def upsert(self, payload):
        self._upsert_rows = [dict(r) for r in payload]
        return self

    def gte(self, col, val):
        self._gte = (str(col), float(val or 0.0))
        return self

    def eq(self, col, val):
        self._eqs[str(col)] = val
        return self

    def order(self, col):
        self._orders.append(str(col))
        return self

    def range(self, start, end):
        self._bounds = (int(start), int(end))
        return self

    def limit(self, n):
        self._limit = int(n)
        return self

    def execute(self):
        if self._upsert_rows is not None:
            self.server.upsert(self.table, self._upsert_rows)
            return SimpleNamespace(data=self._upsert_rows)
        bounds = self._bounds
        if bounds is None and self._limit is not None:
            bounds = (0, max(0, self._limit - 1))
        data = self.server.select(
            self.table,
            gte=self._gte,
            eqs=self._eqs,
            orders=self._orders,
            bounds=bounds,
        )
        return SimpleNamespace(data=data)


class _Client:
    def __init__(self, server: _MemoryServer):
        self.server = server

    def table(self, table: str):
        return _Query(self.server, table)


class _EntityCloud(CloudClient):
    def __init__(self, db, server: _MemoryServer, user_id: str):
        super().__init__(db)
        self._configured = True
        self._user_id = user_id
        self._client = _Client(server)
        self.any_changes_calls = 0
        self.mirror_pull_calls: list[str] = []

    def any_changes_since(self, watermarks):
        self.any_changes_calls += 1
        return False

    def pull_rows(self, table: str, since: float = 0.0):
        self.mirror_pull_calls.append(table)
        return super().pull_rows(table, since)


def _cell(db, record_id: int, column: str):
    return db.fetchone(
        "SELECT value, source, updated_at, is_user_modified, sync_dirty, server_updated_at "
        "FROM cell_state WHERE record_id=? AND column=?",
        (record_id, column),
    )


def _seed_source(db, source_key: str, count: int) -> None:
    rows = [
        {
            "record_key": f"{source_key}-{i}",
            "source_key": source_key,
            "amount": str(100 + i),
            "payee": f"Vendor {i}",
            "source_row": i,
            "updated_at": str(10.0 + i),
            "imported_at": "10.0",
        }
        for i in range(count)
    ]
    FlowTransactionDAO(db).replace_source(source_key, rows)


def test_two_machine_cell_edit_syncs_under_idle_precheck_without_replay(tmp_path, monkeypatch):
    import costflow.services.sync_engine as se

    monkeypatch.setattr(se, "SYNC_IDLE_PRECHECK", True)
    server = _MemoryServer()
    db_a = Database(str(tmp_path / "machine_a.db"))
    db_b = Database(str(tmp_path / "machine_b.db"))
    cloud_a = _EntityCloud(db_a, server, "user-a")
    cloud_b = _EntityCloud(db_b, server, "user-b")

    CellStateDAO(db_a).upsert(101, "amount", "123.45", source="user")
    push = SyncEngine(cloud_a, db_a).push()
    assert push["cell_state"] == 1

    pull = SyncEngine(cloud_b, db_b).pull()
    assert pull.get("idle_skipped") is True
    assert pull["cell_state"] == 1
    assert cloud_b.any_changes_calls == 1
    assert cloud_b.mirror_pull_calls == []
    row = _cell(db_b, 101, "amount")
    assert row["value"] == "123.45"
    assert row["source"] == "cloud"
    assert int(row["is_user_modified"]) == 1
    assert int(row["sync_dirty"]) == 0

    # The .gte(last_pull) boundary row is fetched again, but it is a no-op:
    # no rewrite, no cell_state count, and no visible "download" tick.
    replay = SyncEngine(cloud_b, db_b).pull()
    assert replay.get("idle_skipped") is True
    assert replay["cell_state"] == 0
    assert _cell(db_b, 101, "amount")["value"] == "123.45"

    db_a.close()
    db_b.close()


def test_idle_precheck_cell_state_pull_pages_large_remote_batch(tmp_path, monkeypatch):
    import costflow.services.sync_engine as se

    monkeypatch.setattr(se, "SYNC_IDLE_PRECHECK", True)
    server = _MemoryServer()
    for i in range(1205):
        server.seed_cell(10_000 + i, "status", f"v-{i}", updated_at=float(i + 1))
    db = Database(str(tmp_path / "machine_b.db"))
    cloud = _EntityCloud(db, server, "user-b")

    pull = SyncEngine(cloud, db).pull()

    assert pull.get("idle_skipped") is True
    assert pull["cell_state"] == 1205
    assert cloud.mirror_pull_calls == []
    n = db.fetchone("SELECT COUNT(*) AS n FROM cell_state")
    assert int(n["n"]) == 1205
    assert _cell(db, 10_000, "status")["value"] == "v-0"
    assert _cell(db, 11_204, "status")["value"] == "v-1204"
    db.close()


def test_stale_remote_cell_never_overwrites_newer_local_cloud_value(tmp_path, monkeypatch):
    import costflow.services.sync_engine as se

    monkeypatch.setattr(se, "SYNC_IDLE_PRECHECK", True)
    server = _MemoryServer()
    server.seed_cell(202, "note", "old-cloud", updated_at=10.0)
    db = Database(str(tmp_path / "machine_b.db"))
    db.execute(
        "INSERT INTO cell_state(record_id, column, value, source, updated_at, is_user_modified) "
        "VALUES(202, 'note', 'newer-local-cloud', 'cloud', 1000.0, 0)"
    )

    pull = SyncEngine(_EntityCloud(db, server, "user-b"), db).pull()

    assert pull["cell_state"] == 0
    row = _cell(db, 202, "note")
    assert row["value"] == "newer-local-cloud"
    assert float(row["updated_at"]) == 1000.0
    db.close()


def test_idle_precheck_still_pulls_source_batches_without_mirror_table_work(tmp_path, monkeypatch):
    import costflow.services.sync_engine as se

    monkeypatch.setattr(se, "SYNC_IDLE_PRECHECK", True)
    server = _MemoryServer()
    db_a = Database(str(tmp_path / "machine_a.db"))
    db_b = Database(str(tmp_path / "machine_b.db"))
    cloud_a = _EntityCloud(db_a, server, "user-a")
    cloud_b = _EntityCloud(db_b, server, "user-b")

    _seed_source(db_a, "speed_lark", 4)
    push = SyncEngine(cloud_a, db_a).push()
    assert push["source_pushed"] == 1

    pull = SyncEngine(cloud_b, db_b).pull()

    assert pull.get("idle_skipped") is True
    assert pull["source_applied"] == ["speed_lark"]
    assert cloud_b.mirror_pull_calls == []
    assert FlowTransactionDAO(db_b).count() == 4
    assert SyncEngine(cloud_b, db_b).pull()["source_applied"] == []
    db_a.close()
    db_b.close()


def test_idle_precheck_still_pulls_audit_rows_without_mirror_table_work(tmp_path, monkeypatch):
    import costflow.services.sync_engine as se

    monkeypatch.setattr(se, "SYNC_IDLE_PRECHECK", True)
    server = _MemoryServer()
    db_a = Database(str(tmp_path / "machine_a.db"))
    db_b = Database(str(tmp_path / "machine_b.db"))
    cloud_a = _EntityCloud(db_a, server, "user-a")
    cloud_b = _EntityCloud(db_b, server, "user-b")

    AuditLogDAO(db_a).append(
        entity_type="cell",
        entity_key="404",
        action="modify",
        field_key="amount",
        old_value="1",
        new_value="2",
    )
    push = SyncEngine(cloud_a, db_a).push()
    assert push["audit_pushed"] == 1

    pull = SyncEngine(cloud_b, db_b).pull()

    assert pull.get("idle_skipped") is True
    assert pull["audit_inserted"] == 1
    assert cloud_b.mirror_pull_calls == []
    row = db_b.fetchone("SELECT entity_key, field_key, new_value, synced FROM audit_log")
    assert (row["entity_key"], row["field_key"], row["new_value"], int(row["synced"])) == (
        "404",
        "amount",
        "2",
        1,
    )
    db_a.close()
    db_b.close()


def test_remote_user_conflict_is_logged_and_cloud_displayed(tmp_path, monkeypatch):
    import costflow.services.sync_engine as se

    monkeypatch.setattr(se, "SYNC_IDLE_PRECHECK", True)
    server = _MemoryServer()
    server.seed_cell(303, "scope", "remote-edit", updated_at=50.0)
    db = Database(str(tmp_path / "machine_b.db"))
    db.execute(
        "INSERT INTO cell_state(record_id, column, value, source, updated_at, is_user_modified) "
        "VALUES(303, 'scope', 'local-edit', 'user', 40.0, 1)"
    )

    pull = SyncEngine(_EntityCloud(db, server, "user-b"), db).pull()

    assert pull["cell_state"] == 1
    assert pull["cell_state_conflicts"] == 1
    assert _cell(db, 303, "scope")["value"] == "remote-edit"
    conflicts = ConflictLogDAO(db).unresolved()
    assert len(conflicts) == 1
    assert conflicts[0]["entity_type"] == "cell_state"
    assert conflicts[0]["local_value"] == "local-edit"
    assert conflicts[0]["remote_value"] == "remote-edit"
    db.close()
