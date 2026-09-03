from __future__ import annotations

import subprocess
import sys

from costflow.services.header_filter_spec import HeaderFilterSpec


def test_header_filter_spec_lives_in_qt_free_service() -> None:
    assert HeaderFilterSpec.__module__ == "costflow.services.header_filter_spec"


def test_grid_filter_sort_import_does_not_load_qt_view() -> None:
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "import costflow.services.grid_filter_sort; "
                "assert 'costflow.views.excel_header_menu' not in sys.modules; "
                "assert 'PyQt6' not in sys.modules"
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert probe.returncode == 0, probe.stderr
