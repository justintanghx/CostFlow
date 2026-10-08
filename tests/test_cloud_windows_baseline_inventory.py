"""Offline receipt/privacy and owned timeout contracts; no Windows qualification."""
import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("baseline", SCRIPTS / "cloud_windows_baseline_inventory.py")
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)


def receipt():
    return {"schema": baseline.SCHEMA, "complete": False, "stage": "finished", "processes": [],
            "windows": [{"class": "Shell_TrayWnd", "visible": True, "hwnd": 1, "pid": 2,
                         "tid": 3, "owner_hwnd": 0, "parent_hwnd": 0, "root_owner_hwnd": 1}]}


def test_unknown_class_is_observed_without_classification(tmp_path):
    value = receipt()
    value["windows"][0]["class"] = "UnknownPromptClass"
    path = tmp_path / "worker.json"
    path.write_text(json.dumps(value))
    assert baseline.read_receipt(path) == value


@pytest.mark.parametrize("bad", ["title", "name", "value", "password", "children"])
def test_root_uia_cannot_leak_field_values_or_walk_tree(tmp_path, bad):
    value = receipt()
    value["windows"][0]["uia"] = {"root_only": True, bad: "synthetic-sensitive"}
    path = tmp_path / "worker.json"
    path.write_text(json.dumps(value))
    with pytest.raises(RuntimeError, match="Root-only"):
        baseline.read_receipt(path)


def test_raw_error_messages_rejected(tmp_path):
    value = receipt()
    value["error"] = {"kind": "PermissionError", "message": "synthetic-sensitive", "hresult": "0x00000005"}
    path = tmp_path / "worker.json"
    path.write_text(json.dumps(value))
    with pytest.raises(RuntimeError, match="Sanitized"):
        baseline.read_receipt(path)


def test_uia_metadata_cannot_contain_provider_strings(tmp_path):
    value = receipt()
    value["windows"][0]["uia"] = {"root_only": True, "pid": "synthetic-sensitive"}
    path = tmp_path / "worker.json"
    path.write_text(json.dumps(value))
    with pytest.raises(RuntimeError, match="Numeric UIA"):
        baseline.read_receipt(path)


@pytest.mark.parametrize("change", [{"stage": {"title": "synthetic-sensitive"}},
                                  {"complete": True}, {"windows_stable": "synthetic-sensitive"}])
def test_incomplete_or_untyped_checkpoint_cannot_claim_success(tmp_path, change):
    value = {**receipt(), **change}
    path = tmp_path / "worker.json"
    path.write_text(json.dumps(value))
    with pytest.raises((RuntimeError, TypeError)):
        baseline.read_receipt(path)


def test_symlink_and_oversized_receipts_rejected(tmp_path):
    path = tmp_path / "worker.json"
    path.write_text("x" * (baseline.LIMIT + 1))
    with pytest.raises(RuntimeError, match="Bounded regular"):
        baseline.read_receipt(path)
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(RuntimeError, match="Bounded regular"):
        baseline.read_receipt(link)


def test_real_owned_timeout_preserves_checkpoint_and_reaps_only_worker(tmp_path, monkeypatch):
    path = tmp_path / "worker.json"
    script = tmp_path / "synthetic.py"
    script.write_text("import json,time\nfrom pathlib import Path\n"
                      f"Path({str(path)!r}).write_text({json.dumps(receipt())!r})\n"
                      "time.sleep(30)\n")
    monkeypatch.setattr(baseline, "TIMEOUT", 0.3)
    started = time.monotonic()
    result = baseline.run_owned([sys.executable, str(script)], path, tmp_path)
    assert time.monotonic() - started < 5
    assert result["observer_lifecycle"]["timed_out"] is True
    assert result["observer_lifecycle"]["worker_reaped"] is True
    assert result["complete"] is False
    assert result["windows"][0]["class"] == "Shell_TrayWnd"


def test_real_worker_failure_does_not_expose_stderr(tmp_path):
    script = tmp_path / "synthetic.py"
    script.write_text("import sys\nsys.stderr.write('synthetic-sensitive')\nsys.exit(7)\n")
    result = baseline.run_owned([sys.executable, str(script)], tmp_path / "worker.json", tmp_path)
    assert result["complete"] is False
    assert result["observer_lifecycle"]["exit_code"] == 7
    assert "synthetic-sensitive" not in json.dumps(result)
