"""Refresh the ``Project`` sheet in ``Master Data in Speed Sage.xlsx``.

Source URL:
    https://z1wxnr4c1l.sg.larksuite.com/wiki/Bhc9wMy5iiiPZfk7C5pl0xeLgVh?sheet=7cfd0c

The implementation mirrors the existing ``LarkDataRefreshWorker`` pattern.
To minimise duplication we subclass it (defined in the main ``Lark_Downloader_Pro.py``)
at import time. Because the parent class lives in the main script, we use
a small lazy import in ``run`` so this module remains import-free of PyQt.

Usage:

    from lark_pro.workers.project_refresh import build_project_refresh_worker

    worker = build_project_refresh_worker(script_dir)
    worker.succeeded.connect(...)
    worker.failed.connect(...)
    worker.start()
"""

from __future__ import annotations

import os
from typing import Optional


PROJECT_URL = "https://z1wxnr4c1l.sg.larksuite.com/wiki/Bhc9wMy5iiiPZfk7C5pl0xeLgVh?sheet=7cfd0c"
PROJECT_TARGET_SHEET = "Project"
PROJECT_EXPORT_MAX_COL = 40
PROJECT_TARGET_WORKBOOK = "Master Data in Speed Sage.xlsx"


def build_project_refresh_worker(script_dir: str):
    """Construct a worker that exports the Project wiki sheet and overwrites
    the ``Project`` sheet of ``Master Data in Speed Sage.xlsx``.

    The returned object is a QThread subclass; call ``worker.start()``.
    """
    # Lazy import — the parent class lives in the (large) main script.
    import importlib
    main_mod = importlib.import_module("Lark_Downloader_Pro")
    parent = getattr(main_mod, "LarkDataRefreshWorker")

    class ProjectRefreshWorker(parent):  # type: ignore[misc, valid-type]
        def __init__(self, sdir: str):
            super().__init__(sdir)
            # Use a sibling profile so we don't fight the main Lark refresh
            # for the same session lock.
            self.profile_dir = os.path.join(self.script_dir, "chrome_profile", "lark_project")

        def export_lark_data_with_browser(self, playwright, headless):
            context = None
            try:
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir=self.profile_dir,
                    headless=headless,
                    accept_downloads=True,
                    viewport={"width": 1366, "height": 900},
                    locale="zh-CN",
                )
                page = context.pages[0] if context.pages else context.new_page()
                project_path = self.export_lark_excel(
                    page,
                    interactive_login=not headless,
                    export_url=PROJECT_URL,
                    expected_url_marker="wiki/Bhc9wMy5iiiPZfk7C5pl0xeLgVh",
                    prefix="project_export",
                    page_label="Project",
                    login_message="检测到需要登录，请在弹出的浏览器中完成飞书登录，以便导出 Project 工作表。",
                    timeout_debug_name="project_timeout",
                    download_range_table_name=PROJECT_TARGET_SHEET,
                )
                return [project_path]
            finally:
                if context:
                    try:
                        context.close()
                    except Exception:
                        pass

        def run(self):  # type: ignore[override]
            from PyQt6.QtCore import QThread  # noqa: F401
            import traceback

            try:
                os.makedirs(self.profile_dir, exist_ok=True)
                os.makedirs(self.download_dir, exist_ok=True)
                os.makedirs(self.backup_dir, exist_ok=True)
                from playwright.sync_api import sync_playwright

                with sync_playwright() as p:
                    try:
                        self.emit_stage_progress("正在获取 Project 数据", 5)
                        self.downloaded_paths = self.export_lark_data_with_browser(p, headless=True)
                    except getattr(main_mod, "LarkLoginRequiredError"):
                        self.require_login_signal.emit()
                        self.downloaded_paths = self.export_lark_data_with_browser(p, headless=False)

                target_path = os.path.join(self.script_dir, PROJECT_TARGET_WORKBOOK)
                project_path = self.downloaded_paths[0] if self.downloaded_paths else ""
                self.emit_stage_progress("正在整理 Project 数据", 70)
                # Project sheet pipeline: paste into the workbook's Project sheet.
                self.merge_export_into_workbook(
                    project_path,
                    target_path,
                    source_sheet_name=PROJECT_TARGET_SHEET,
                    target_sheet_name=PROJECT_TARGET_SHEET,
                    max_col=PROJECT_EXPORT_MAX_COL,
                    fill_geturl=False,
                    allow_first_source_sheet=True,
                    require_data_rows=False,
                )
                self.remove_downloaded_file()
                self.emit_stage_progress("Project 已更新", 95)
                self.succeeded.emit(target_path, project_path)
            except Exception as e:
                traceback.print_exc()
                self.failed.emit(str(e))

    return ProjectRefreshWorker(script_dir)
