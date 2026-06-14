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
