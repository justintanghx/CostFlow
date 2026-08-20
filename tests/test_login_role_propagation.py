"""Cloud login keeps role authority in the live session, never local business tables."""

from __future__ import annotations

import pytest

from costflow.db import open_db
from costflow.services.session import SessionContext
from costflow.views.cloud_login_dialog import _apply_session


class _Cloud:
    def __init__(self, role):
        self._role = role

    def current_role(self):
        return self._role


class _Win:
    pass


def _win(db, role):
    window = _Win()
    window._costflow_db = db
    window._costflow_cloud = _Cloud(role)
    window.session = SessionContext()
    return window


def _local_identity_rows(db, user_id: str) -> tuple[int, int]:
    profile = db.fetchone(
        "SELECT COUNT(*) AS n FROM cloud_profiles WHERE user_id=?",
        (user_id,),
    )
    roles = db.fetchone(
        "SELECT COUNT(*) AS n FROM cloud_user_roles WHERE user_id=?",
        (user_id,),
    )
    return int(profile["n"]), int(roles["n"])


def test_online_login_applies_cloud_role_to_live_session_without_local_rows(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    window = _win(db, "special_editor")

    _apply_session(window, "u-1", "zhang", role="special_editor", offline=False)

    assert window.session.user_id == "u-1"
    assert window.session.roles == ("special_editor",)
    assert window.session.is_offline is False
    assert _local_identity_rows(db, "u-1") == (0, 0)
    db.close()


def test_online_login_refreshes_visible_account_identity(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    window = _win(db, "editor")
    refreshed = []
    window._nav_refresh_user = lambda: refreshed.append(
        (window.session.username, window.session.roles)
    )

    _apply_session(window, "u-1", "qa-user", role="editor", offline=False)

    assert refreshed == [("qa-user", ("editor",))]
    db.close()


def test_online_guest_role_is_live_only_without_local_authority(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    window = _win(db, "guest")

    _apply_session(window, "u-2", "lee", role="guest", offline=False)

    assert window.session.roles == ("guest",)
    assert _local_identity_rows(db, "u-2") == (0, 0)
    db.close()


def test_offline_session_is_rejected_without_reusing_a_prior_cloud_role(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    window = _win(db, "super_admin")
    _apply_session(window, "u-3", "justin", role="super_admin", offline=False)
    assert window.session.roles == ("super_admin",)

    window._costflow_cloud = _Cloud("")
    with pytest.raises(RuntimeError, match="authoritative cloud identity"):
        _apply_session(window, "u-3", "justin", role="", offline=True)

    assert window.session.roles == ("super_admin",)
    assert window.session.is_offline is False
    assert _local_identity_rows(db, "u-3") == (0, 0)
    db.close()


def test_local_user_still_does_not_create_cloud_identity_rows(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    window = _win(db, "super_admin")

    with pytest.raises(RuntimeError, match="authoritative cloud identity"):
        _apply_session(window, "local", "", role="super_admin", offline=False)

    assert _local_identity_rows(db, "local") == (0, 0)
    db.close()
