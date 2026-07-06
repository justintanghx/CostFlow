"""Unit tests for the standard project-folder helpers in ``costflow.paths``.

These guard the inputs/data separation introduced by the layout refactor,
including the legacy fallback that keeps upgrading users working when their
source files still sit directly under the app root.
"""

import os

import pytest

from costflow import paths

pytestmark = pytest.mark.unit


def test_inputs_and_data_dirs_are_created(tmp_path):
    root = str(tmp_path)
    idir = paths.inputs_dir(root)
    ddir = paths.data_dir(root)
    assert idir == os.path.join(root, "inputs")
    assert ddir == os.path.join(root, "data")
    assert os.path.isdir(idir)
    assert os.path.isdir(ddir)


def test_runtime_subdirs_live_under_data(tmp_path):
    root = str(tmp_path)
    for helper, name in (
        (paths.logs_dir, "logs"),
        (paths.downloads_dir, "downloads"),
        (paths.backups_dir, "backups"),
        (paths.state_dir, "state"),
        (paths.diagnostics_dir, "diagnostics"),
    ):
        path = helper(root)
        assert path == os.path.join(root, "data", name)
        assert os.path.isdir(path)


def test_db_path_is_under_data(tmp_path):
    root = str(tmp_path)
    assert paths.db_path(root) == os.path.join(root, "data", "costflow.db")


def test_input_path_prefers_inputs_folder(tmp_path):
    root = str(tmp_path)
    canonical = os.path.join(paths.inputs_dir(root), "Sample.xlsx")
    with open(canonical, "w", encoding="utf-8") as f:
        f.write("x")
    assert paths.input_path("Sample.xlsx", root) == canonical


def test_input_path_falls_back_to_legacy_root(tmp_path):
    root = str(tmp_path)
    paths.inputs_dir(root)  # exists but empty
    legacy = os.path.join(root, "Legacy.xlsx")
    with open(legacy, "w", encoding="utf-8") as f:
        f.write("x")
    assert paths.input_path("Legacy.xlsx", root) == legacy


def test_input_path_defaults_to_inputs_when_missing(tmp_path):
    root = str(tmp_path)
    expected = os.path.join(root, "inputs", "Missing.xlsx")
    assert paths.input_path("Missing.xlsx", root) == expected


def test_named_input_helpers_use_known_filenames(tmp_path):
    root = str(tmp_path)
    assert paths.workbook_path(root).endswith(os.path.join("inputs", "Lark&Ramp_total.xlsx"))
    assert paths.master_data_path(root).endswith(
        os.path.join("inputs", "Master Data in Speed Sage.xlsx")
    )


def test_asset_path_points_into_package_assets():
    logo = paths.asset_path("logo.png")
    assert logo.endswith(os.path.join("costflow", "assets", "logo.png"))
    assert os.path.isfile(logo)
