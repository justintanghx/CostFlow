"""Real filesystem retirement with preservation, retry and native worker entry."""

import hashlib
import json
import os
from copy import deepcopy
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QWidget

from costflow.services.retired_translation_resources import SCHEMA, retire_translation_resources

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Installed translation retirement uses Windows file handles")


@pytest.fixture
def bundle(tmp_path):
    base = tmp_path / "CostFlow" / "bundles"
    contents = {
        "translation_model": {"MODELS.json": b'known model index', "blobs/sha256-fixture": b'known model bytes'},
        "ollama_runtime": {"ollama.exe": b'known private engine', "lib/ollama/ggml-cpu.dll": b'known cpu'},
    }
    catalog = {"schema": SCHEMA, "resources": {}}
    for name, files in contents.items():
        catalog["resources"][name] = {
            "marker": "MODELS.json" if name == "translation_model" else "ollama.exe",
            "files": {relative: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                      for relative, data in files.items()},
        }
        for relative, data in files.items():
            path = base / name / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    return base, catalog


def test_private_files_retire_after_manifest_record_without_touching_user_data(bundle):
    base, catalog = bundle
    user_data = base.parent / "costflow.db"
    shared = base.parent / "shared-model"
    user_data.write_bytes(b'financial data')
    shared.write_bytes(b'known model bytes')
    plans = []

    def record(result):
        new = [item for item in result["planned"] if item["path"] not in result["deleted"]]
        assert new and all(Path(item["path"]).is_file() for item in new)
        plans.append(deepcopy(result))

    result = retire_translation_resources([base], catalog=catalog, record_plan=record)
    assert len(plans) == 2 and len(result["deleted"]) == 4 and not result["issues"]
    assert result["bytes_freed"] == sum(f["size"] for item in catalog["resources"].values() for f in item["files"].values())
    assert base.is_dir() and not list(base.iterdir())
    assert user_data.read_bytes() == b'financial data' and shared.read_bytes() == b'known model bytes'
    assert not retire_translation_resources([base], catalog=catalog)["deleted"]


@pytest.mark.parametrize("change", ["unknown_file", "unknown_directory", "changed", "missing_marker", "hardlink"])
def test_unverified_resource_is_kept_while_independent_known_component_retires(bundle, change):
    base, catalog = bundle
    root = base / "translation_model"
    blob = root / "blobs/sha256-fixture"
    if change == "unknown_file":
        (root / "user-notes.txt").write_text("keep me", encoding="utf-8")
    elif change == "unknown_directory":
        (root / "user-files").mkdir()
    elif change == "changed":
        blob.write_bytes(b'edited model')
    elif change == "missing_marker":
        (root / "MODELS.json").unlink()
    else:
        os.link(blob, base.parent / "shared-hardlink")
    before = {str(p): p.read_bytes() for p in root.rglob('*') if p.is_file()}
    result = retire_translation_resources([base], catalog=catalog)
    assert result["issues"] and root.is_dir() and not (base / "ollama_runtime").exists()
    assert before == {str(p): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_symlinked_resource_cannot_delete_external_files(bundle):
    base, catalog = bundle
    external = base.parent / "external"
    external.mkdir()
    (external / "private.txt").write_bytes(b'preserve')
    (base / "translation_model" / "outside").symlink_to(external, target_is_directory=True)
    result = retire_translation_resources([base], catalog=catalog)
    assert result["issues"] and (external / "private.txt").read_bytes() == b'preserve'
    assert (base / "translation_model" / "MODELS.json").is_file()


def test_cancel_after_partial_unlink_keeps_marker_and_retries(bundle):
    base, catalog = bundle
    engine = base / "ollama_runtime"
    cpu = engine / "lib/ollama/ggml-cpu.dll"
    result = retire_translation_resources([base], catalog=catalog, cancelled=lambda: not cpu.exists())
    assert result["cancelled"] and result["deleted"] == [str(cpu)]
    assert (engine / "ollama.exe").is_file()
    retry = retire_translation_resources([base], catalog=catalog)
    assert not retry["issues"] and len(retry["deleted"]) == 3
    assert not list(base.iterdir())


def test_locked_file_keeps_marker_and_retry_can_finish(bundle):
    base, catalog = bundle
    with (base / "ollama_runtime/lib/ollama/ggml-cpu.dll").open("r+b"):
        result = retire_translation_resources([base], catalog=catalog)
    assert result["issues"] and (base / "ollama_runtime/ollama.exe").exists()
    assert not retire_translation_resources([base], catalog=catalog)["issues"]


@pytest.mark.parametrize("same_identity", [False, True])
def test_file_changed_after_planning_is_not_deleted(bundle, same_identity):
    base, catalog = bundle
    changed = base / "ollama_runtime/lib/ollama/ggml-cpu.dll"
    original = changed.stat()
    replacement = b'new bytes' if same_identity else b'user replacement'

    def record(result):
        if changed.exists():
            changed.write_bytes(replacement)
            if same_identity:
                os.utime(changed, ns=(original.st_atime_ns, original.st_mtime_ns))
                assert changed.stat().st_size == original.st_size
                assert changed.stat().st_ino == original.st_ino
                assert changed.stat().st_mtime_ns == original.st_mtime_ns

    result = retire_translation_resources([base], catalog=catalog, record_plan=record)
    assert result["issues"] and changed.read_bytes() == replacement
    assert (base / "ollama_runtime/ollama.exe").exists()


def test_parent_replacement_and_writes_are_denied_until_verified_handle_deletes(bundle, monkeypatch, tmp_path):
    import costflow.services._retirement_windows as windows

    base, catalog = bundle
    target = base / "ollama_runtime/lib/ollama/ggml-cpu.dll"
    parent, destination = target.parent, target.parent.with_name("replacement")
    assert parent.resolve().is_relative_to(tmp_path.resolve())
    assert destination.resolve().is_relative_to(tmp_path.resolve())
    original = windows._dispose
    attempts = []

    def dispose(api, handle):
        if not attempts:
            with pytest.raises(PermissionError):
                parent.rename(destination)
            with pytest.raises(PermissionError):
                target.write_bytes(b'new bytes')
            attempts.append(True)
        original(api, handle)

    monkeypatch.setattr(windows, "_dispose", dispose)
    result = retire_translation_resources([base], catalog=catalog)
    assert attempts == [True] and not result["issues"] and len(result["deleted"]) == 4
    assert not destination.exists()


def test_source_process_never_discovers_installed_or_shared_resource_paths(monkeypatch):
    import costflow.paths as paths

    monkeypatch.setattr(paths.sys, "frozen", False, raising=False)
    monkeypatch.setattr(paths, "appdata_base", lambda: pytest.fail("source checkout must not inspect installed resources"))
    assert paths.retired_translation_roots() == ()


def test_frozen_paths_include_private_bundles_and_custom_inno_but_not_shared_store(monkeypatch, tmp_path):
    import sys
    from contextlib import nullcontext

    import costflow.paths as paths

    install = tmp_path / "custom-install"
    current = install / "current"
    current.mkdir(parents=True)
    (install / "Update.exe").write_bytes(b'fixture')
    old = tmp_path / "old-custom-inno"
    private = tmp_path / "appdata" / "CostFlow"
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(paths.sys, "executable", str(current / "CostFlow.exe"))
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setattr(paths, "appdata_base", lambda: str(private))
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "shared-ollama"))
    registry = SimpleNamespace(HKEY_CURRENT_USER=1, HKEY_LOCAL_MACHINE=2, KEY_WOW64_64KEY=4,
                               KEY_WOW64_32KEY=8, KEY_READ=16,
                               OpenKey=lambda *args: nullcontext(object()),
                               QueryValueEx=lambda *args: (str(old), 1))
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert paths.retired_translation_roots() == (private / "bundles", private / "bundles.incoming", current, install, old)


def test_manifest_write_failure_prevents_all_resource_deletion(bundle):
    base, catalog = bundle

    def failed(result):
        raise PermissionError("read-only state directory")

    result = retire_translation_resources([base], catalog=catalog, record_plan=failed)
    assert len(result["issues"]) == 2 and not result["deleted"] and result["bytes_freed"] == 0
    assert (base / "translation_model/MODELS.json").exists()
    assert (base / "ollama_runtime/ollama.exe").exists()


def test_normal_window_shutdown_cancels_and_drains_retirement_worker(qtbot, monkeypatch, tmp_path):
    import costflow.workers.resource_retirement_worker as workers
    from costflow.app.main_window import MainWindow

    started = Event()

    def pending(roots, *, cancelled, record_plan):
        started.set()
        while not cancelled():
            workers.ResourceRetirementWorker.msleep(1)
        return {"cancelled": True}

    monkeypatch.setattr(workers, "retire_translation_resources", pending)
    worker = workers.ResourceRetirementWorker((), tmp_path / "report.json")
    window = SimpleNamespace(_resource_retirement_worker=worker, source_refresh_workers={},
                             _v2_log_update_apply_shutdown=lambda _: None)
    window._v2_stop_worker_for_update_apply = lambda *args, **kwargs: MainWindow._v2_stop_worker_for_update_apply(window, *args, **kwargs)
    worker.start()
    qtbot.waitUntil(started.is_set)
    try:
        assert MainWindow._v2_stop_running_qthreads_for_close(window)
        assert not worker.isRunning() and worker.result == {"cancelled": True}
    finally:
        worker.cancel()
        assert worker.wait(5000)


@pytest.mark.parametrize("unknown", [False, True])
def test_post_login_worker_entry_reports_real_terminal_and_preserves_unknown(bundle, qtbot, monkeypatch, tmp_path, unknown):
    import costflow.app.controllers.resource_retirement as controller
    import costflow.services.retired_translation_resources as service

    base, catalog = bundle
    manifest = tmp_path / "catalog.json"
    manifest.write_text(json.dumps(catalog), encoding="utf-8")
    if unknown:
        (base / "translation_model/user.txt").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(service, "asset_path", lambda _: str(manifest))
    monkeypatch.setattr(controller, "retired_translation_roots", lambda: (base,))
    monkeypatch.setattr(controller, "state_dir", lambda: str(tmp_path))
    monkeypatch.setattr(controller, "log_update_phase", lambda _: None)
    window = QWidget()

    def stop_before_close(widget):
        active = widget.__dict__.get("_resource_retirement_worker")
        if active is not None:
            active.cancel()
            assert active.wait(5000)

    qtbot.addWidget(window, before_close_func=stop_before_close)
    controller.start_resource_retirement(window)
    worker = window._resource_retirement_worker
    assert worker is not None
    qtbot.waitUntil(lambda: window._resource_retirement_worker is None, timeout=5000)
    report = json.loads((tmp_path / "retired-translation-resources-v1.json").read_text(encoding="utf-8"))
    assert bool(report["issues"]) == unknown and report["bytes_freed"] > 0
    dialogs = window.findChildren(controller.SourceImportPreviewDialog)
    assert bool(dialogs) == unknown
    if unknown:
        assert dialogs[0].isVisible() and str(base / "translation_model") in dialogs[0].details.toPlainText()
        dialogs[0].close()
    controller.start_resource_retirement(window)
    assert window._resource_retirement_worker is None
