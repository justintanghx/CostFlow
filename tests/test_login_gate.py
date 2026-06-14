"""Phase 1 (登录/权限/同步) — login-gate foundations.

These tests guard the behaviour-preserving split of the DB-open path out of the
heavy costflow warm-up (``ensure_db_only`` vs ``ensure_costflow``), and — in
later commits — the session identity and the login-gate bypasses.

They must never block on a dialog: the gate lives in ``main()`` (which the GUI
fixtures never call) and every gate path honours ``PYTEST_CURRENT_TEST``.
"""

from __future__ import annotations


def test_ensure_db_only_is_lightweight_and_composable(qapp, tmp_path, monkeypatch):
    """``ensure_db_only`` opens the DB + cloud client but skips the heavy warm-up;
    a later ``ensure_costflow`` reuses the same DB handle and builds the cache."""
    import CostFlow

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        assert w._costflow_db is None
        assert w._costflow_cache is None

        # Lightweight path: DB + cloud client only, no cache.
        w.ensure_db_only()
        assert w._costflow_db is not None
        assert w._costflow_cloud is not None
        assert w._costflow_cache is None  # heavy warm-up NOT done yet
        db_handle = w._costflow_db

        # Idempotent — second call neither reopens the DB nor rebuilds the client.
        cloud = w._costflow_cloud
        w.ensure_db_only()
        assert w._costflow_db is db_handle
        assert w._costflow_cloud is cloud

        # Full init reuses the same handle and finally builds the cache.
        w.ensure_costflow()
        assert w._costflow_cache is not None
        assert w._costflow_db is db_handle  # did not reopen the DB
    finally:
        w.close()


def test_ensure_costflow_standalone_still_full_inits(qapp, tmp_path, monkeypatch):
    """The fixtures call ``ensure_costflow()`` directly with no prior
    ``ensure_db_only``; it must still open the DB and build the cache in one shot."""
    import CostFlow

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        w.ensure_costflow()
        assert w._costflow_db is not None
        assert w._costflow_cache is not None
    finally:
        w.close()


def test_session_context_defaults_to_local():
    """A fresh session is the offline ``local`` super-admin identity."""
    from costflow.services.session import LOCAL_USER_ID, SessionContext

    s = SessionContext()
    assert s.user_id == LOCAL_USER_ID == "local"
    assert s.is_local
    assert s.roles == ()
    assert s.label == "local"


def test_session_context_apply_and_reset():
    """``apply_login`` fills the real identity; ``reset_local`` returns to default."""
    from costflow.services.session import SessionContext

    s = SessionContext()
    s.apply_login(
        user_id="u-123",
        username="zhangsan",
        display_name="张三",
        roles=["editor"],
        is_offline=True,
    )
    assert s.user_id == "u-123"
    assert not s.is_local
    assert s.username == "zhangsan"
    assert s.label == "张三"
    assert s.roles == ("editor",)
    assert s.is_offline is True

    s.reset_local()
    assert s.is_local
    assert s.user_id == "local"
    assert s.roles == ()
    assert s.is_offline is False


def test_main_window_has_local_session_by_default(qapp, tmp_path, monkeypatch):
    """MainWindow starts with the local identity; ``_current_user_id`` reflects it."""
    import CostFlow

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        assert w.session.user_id == "local"
        assert w._current_user_id() == "local"
    finally:
        w.close()
