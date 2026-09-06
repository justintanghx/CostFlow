"""Deferred installed-client migration for retired private translation resources."""

import os
from pathlib import Path

from costflow.paths import retired_translation_roots, state_dir
from costflow.services.i18n import current_language
from costflow.services.retired_translation_resources import RESOURCE_NAMES
from costflow.services.velopack_bridge import log_update_phase
from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
from costflow.workers.resource_retirement_worker import ResourceRetirementWorker


def _show_issues(window, paths):
    english = current_language() == "en"
    title = "Old resource cleanup" if english else "旧资源清理"
    message = (
        "Some old translation resources were kept because their identity could not be verified or files were in use. "
        "CostFlow can continue. Close applications using these files and restart to retry; keep unknown or shared files.\n\n"
        if english else "部分旧翻译资源因身份无法确认或文件被占用而保留，软件可以继续使用。"
        "请关闭占用这些文件的程序后重启重试；未知或共享文件请保留。\n\n"
    )
    dialog = SourceImportPreviewDialog(window, title, message + "\n".join(map(str, paths)), confirm=False)
    dialog.finished.connect(dialog.deleteLater)
    dialog.show()


def start_resource_retirement(window):
    roots = retired_translation_roots()
    if not roots or window.__dict__.get("_resource_retirement_started"):
        return
    if not any(os.path.lexists(root / name) for root in roots for name in RESOURCE_NAMES):
        return  # Keep the previous successful migration report; nothing remains to retire.
    window._resource_retirement_started = True
    try:
        report_path = Path(state_dir()) / "retired-translation-resources-v1.json"
    except OSError as error:
        log_update_phase(f"resource retirement setup error={type(error).__name__}")
        _show_issues(window, roots)
        return
    worker = ResourceRetirementWorker(roots, report_path, window)
    window._resource_retirement_worker = worker

    def finished():
        window._resource_retirement_worker = None
        result = worker.result or {}
        issues = result.get("issues", [])
        log_update_phase(f"resource retirement bytes={result.get('bytes_freed', 0)} issues={len(issues)} error={worker.error or 'none'}")
        if not worker.isInterruptionRequested() and (worker.error or issues):
            _show_issues(window, [item["path"] for item in issues] or [report_path])
        worker.deleteLater()

    worker.finished.connect(finished)
    worker.start()
