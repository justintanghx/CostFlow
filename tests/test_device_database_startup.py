"""The pre-login SQLite gate preserves the original open failure and user files."""

import sqlite3

import pytest

from costflow.app.controllers import cloud_authority
from costflow.app.controllers.workbook import WorkbookMixin


class StartupWindow(WorkbookMixin):
    def __init__(self, root):
        self.root = str(root)
        self._costflow_db = None
        # These tests exercise database startup, without constructing a network client.
        self._costflow_cloud = object()

    def script_dir(self):
        return self.root

    def _v2_cloud_authority_active(self):
        return True

    def _v2_request_authoritative_view(self):
        return True


@pytest.fixture
def startup(monkeypatch, tmp_path):
    from costflow import db

    database_path = tmp_path / "device.sqlite"
    monkeypatch.setattr(db, "_db_instance", None)
    monkeypatch.setattr(db, "default_db_path", lambda _root: str(database_path))
    errors = []
    logins = []

    def diagnostic(_key, error, **_kwargs):
        errors.append(error)
        return "sanitized diagnostic reference"

    monkeypatch.setattr(cloud_authority, "_ui_error_message", diagnostic)
    window = StartupWindow(tmp_path)

    def run():
        return cloud_authority.run_cloud_startup_gate(
            window,
            login_gate=lambda *_args, **_kwargs: logins.append(True) or True,
            error_reporter=lambda *_args: None,
        )

    yield database_path, window, errors, logins, run
    if db._db_instance is not None:
        db._db_instance.close()


@pytest.mark.parametrize("failure", ["not_sqlite", "directory"])
def test_sqlite_open_error_reaches_startup_diagnostic_without_changing_input(startup, failure):
    path, window, errors, logins, run = startup
    if failure == "not_sqlite":
        original = b"synthetic non-database input; never a user's file"
        path.write_bytes(original)
    else:
        path.mkdir()

    assert run() is False
    assert len(errors) == 1
    assert isinstance(errors[0], sqlite3.DatabaseError)
    assert errors[0].sqlite_errorcode & 0xFF in {sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CANTOPEN}
    assert logins == []
    assert window._costflow_db is None
    if failure == "not_sqlite":
        assert path.read_bytes() == original
    else:
        assert path.is_dir() and list(path.iterdir()) == []


def test_temporary_sqlite_lock_is_reported_then_existing_file_can_start(startup, monkeypatch):
    path, window, errors, logins, run = startup
    from costflow import db

    original_connect = sqlite3.connect
    owner = original_connect(path, isolation_level=None)
    owner.execute("create table sentinel(value text)")
    owner.execute("insert into sentinel values ('preserved')")
    owner.execute("begin exclusive")

    def short_timeout(*args, **kwargs):
        kwargs["timeout"] = 0.02
        return original_connect(*args, **kwargs)

    monkeypatch.setattr(db.sqlite3, "connect", short_timeout)
    try:
        assert run() is False
        assert isinstance(errors[0], sqlite3.OperationalError)
        assert errors[0].sqlite_errorcode == sqlite3.SQLITE_BUSY
        assert logins == []
    finally:
        owner.execute("rollback")
        owner.close()

    assert run() is True
    assert logins == [True]
    assert window._costflow_db is not None
    with original_connect(path) as verification:
        assert verification.execute("select value from sentinel").fetchall() == [("preserved",)]


def test_non_sqlite_open_failure_is_not_replaced_with_generic_database_error(startup, monkeypatch):
    _path, _window, errors, logins, run = startup
    from costflow import db

    original = PermissionError("synthetic denied device-settings directory")

    def denied(*_args, **_kwargs):
        raise original

    monkeypatch.setattr(db, "open_db", denied)
    assert run() is False
    assert errors == [original]
    assert logins == []
