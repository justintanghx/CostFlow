"""Retained UI tests must release each real window before the next case."""

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent

from tests.conftest import main_window as main_window_fixture

pytestmark = pytest.mark.gate_b


def test_selection_module_collection_does_not_create_qt_application():
    import subprocess
    import sys

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from PyQt6.QtWidgets import QApplication; "
                "import tests.test_selection_stats; "
                "assert QApplication.instance() is None, "
                "'collection must not own the Qt application lifecycle'"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_main_window_fixture_destroys_window_and_children(qapp, tmp_path, monkeypatch):
    fixture = main_window_fixture.__wrapped__(qapp, tmp_path, monkeypatch)
    window = next(fixture)
    grid = window._v2_dyn_grid
    destroyed = []
    window.destroyed.connect(lambda: destroyed.append(True))
    try:
        with pytest.raises(StopIteration):
            next(fixture)
        assert destroyed == [True], "fixture teardown must deliver the window's deferred deletion"
        assert sip.isdeleted(window)
        assert sip.isdeleted(grid), "closed test windows must not retain their full widget trees"
    finally:
        # The old fixture deliberately fails above; still release that test's
        # window so its failure cannot contaminate the next test.
        if not sip.isdeleted(window):
            window.deleteLater()
            QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
