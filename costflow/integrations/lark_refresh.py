"""Lark bitable export workers (Speed Lark / Payment Lark).

These Playwright-driven QThread workers log into Lark, export the configured
bitable view and ingest the downloaded artifact into SQLite. ``sync_playwright``
is imported lazily inside ``run`` so importing this module never requires
Playwright to be installed.
"""

import csv
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime

from playwright.sync_api import sync_playwright
from PyQt6.QtCore import QThread, pyqtSignal

from costflow.constants import (
    LARK_BASE_EXPORT_URL,
    LARK_BASE_ID,
    LARK_DOWNLOAD_RANGE_TABLE_NAME,
    LARK_EXPORT_MAX_COL,
    LARK_FORMULA_START_ROW,
    LARK_SOURCE_SHEET_NAME,
    LARK_TARGET_SHEET_NAME,
    LARK_TARGET_WORKBOOK_NAME,
    PAYMENT_BASE_EXPORT_URL,
    PAYMENT_BASE_ID,
    PAYMENT_DOWNLOAD_RANGE_TABLE_NAME,
    PAYMENT_EXPORT_MAX_COL,
    PAYMENT_TARGET_SHEET_NAME,
    SOURCE_PAYMENT_LARK,
    SOURCE_SPEED_LARK,
)
from costflow.integrations.source_ingestion import ingest_source_artifact_for_root
from costflow.locks import EXCEL_WRITE_LOCK, LARK_BROWSER_PROFILE_LOCK
from costflow.paths import (
    backups_dir,
    chrome_profile_dir,
    downloads_dir,
    is_drive_root,
    resolve_script_dir,
    workbook_path,
)
from costflow.services.browser_runtime import launch_persistent
from costflow.text_utils import clean_text


class LarkLoginRequiredError(RuntimeError):
    pass


class SourceRefreshCancelled(RuntimeError):
    """The desktop closed before its local browser collection completed."""


class LarkPageUnreachableError(RuntimeError):
    """页面根本没加载出来(连不上飞书服务器, 多为网络/代理问题)。

    G1(owner 2026-06-23): 此前网络连不上飞书 Base 时, 页面只是空白转圈/最终落到 chrome-error,
    而 wait_for_bitable_ready 仅凭"URL 命中"就误判为就绪 → 接着报"找不到更多按钮/页面改版/无权限",
    把真因(网络/代理连不上)藏了起来。用本异常在源头报真话。不被登录重试逻辑捕获(只认 Login 异常)。
    """

    pass


class LarkDataRefreshWorker(QThread):
    progress = pyqtSignal(str)
    require_login_signal = pyqtSignal()
    succeeded = pyqtSignal(str, str)
    failed = pyqtSignal(str)

    MORE_BUTTON_SELECTORS = [
        "button:has(svg[data-icon='MoreOutlined'])",
        "button:has([data-icon='MoreOutlined'])",
        ".more-btn",
        "button.more-btn",
        "button[aria-label*='更多']",
        "button[aria-label*='More']",
        "button[aria-label*='more']",
        "button[title*='更多']",
        "button[title*='More']",
        "[data-testid*='more']",
        "[class*='more']",
        "button:has-text('更多')",
        "button:has-text('More')",
        "span:has-text('更多')",
        "span:has-text('...')",
        "span:has-text('···')",
    ]
    EXPORT_ITEM_SELECTORS = [
        ".navigation-bar__moreMenu_v3-export",
        "div.ud__dropdown-menu-item:has-text('导出')",
        "li.ud__dropdown-menu-item:has-text('导出')",
        "[role='menuitem']:has-text('导出')",
        "div.ud__dropdown-menu-item:has-text('导出为')",
        "[role='menuitem']:has-text('导出为')",
        "div.ud__dropdown-menu-item:has-text('Export')",
        "li.ud__dropdown-menu-item:has-text('Export')",
        "[role='menuitem']:has-text('Export')",
    ]
    EXCEL_CSV_SELECTORS = [
        "div.ud__dropdown-menu-item:has-text('Excel/CSV 文件')",
        "[role='menuitem']:has-text('Excel/CSV 文件')",
        'text="Excel/CSV 文件"',
        "div.ud__dropdown-menu-item:has-text('Excel / CSV 文件')",
        "[role='menuitem']:has-text('Excel / CSV 文件')",
        'text="Excel / CSV 文件"',
        "div.ud__dropdown-menu-item:has-text('Excel/CSV文件')",
        "[role='menuitem']:has-text('Excel/CSV文件')",
        'text="Excel/CSV文件"',
        "div.ud__dropdown-menu-item:has-text('Excel/CSV')",
        "[role='menuitem']:has-text('Excel/CSV')",
        'text="Excel/CSV"',
        "div.ud__dropdown-menu-item:has-text('Excel')",
        "[role='menuitem']:has-text('Excel')",
        "li.ud__dropdown-menu-item:has-text('Excel')",
        "text=/Excel\\s*\\/?\\s*CSV/i",
    ]
    DOWNLOAD_RANGE_SELECTORS = [
        "div[role='option']:has-text('当前数据表的全部数据')",
        "li[role='option']:has-text('当前数据表的全部数据')",
        "[class*='option']:has-text('当前数据表的全部数据')",
        "[class*='item']:has-text('当前数据表的全部数据')",
        "label:has-text('当前数据表的全部数据')",
        "div:has-text('当前数据表的全部数据')",
        'text="当前数据表的全部数据"',
        "div[role='option']:has-text('All data in current table')",
        "li[role='option']:has-text('All data in current table')",
        "[class*='option']:has-text('All data in current table')",
        "[class*='item']:has-text('All data in current table')",
        "label:has-text('All data in current table')",
        "div:has-text('All data in current table')",
        'text="All data in current table"',
    ]
    ALL_TABLES_RANGE_TITLES = ["Construction Cost Request"]
    ALL_TABLES_RANGE_SUBTITLES = [
        "全部数据表",
        "所有数据表",
        "All tables",
        "All data tables",
        "All data in all tables",
    ]
    CURRENT_TABLE_RANGE_SUBTITLES = ["当前数据表的全部数据", "All data in current table"]
    SEMANTIC_DOWNLOAD_RANGE_DROPDOWN_SELECTORS = [
        "div[role='dialog'] [role='combobox']",
        "div[role='dialog'] [aria-haspopup='listbox']",
    ]
    DOWNLOAD_RANGE_DROPDOWN_SELECTORS = [
        *SEMANTIC_DOWNLOAD_RANGE_DROPDOWN_SELECTORS,
        "div[role='dialog'] [role='combobox']:has-text('Construction Cost Request')",
        "div[role='dialog'] [class*='select']:has-text('Construction Cost Request')",
        "div[role='dialog'] [class*='dropdown']:has-text('Construction Cost Request')",
        "div[role='dialog'] div:has-text('Construction Cost Request')",
    ]
    DOWNLOAD_BUTTON_SELECTORS = [
        # Simplified Chinese
        "div[role='dialog'] button.ud__button--filled:has-text('下载')",
        "div[role='dialog'] button:has-text('下载')",
        "button.ud__button--filled:has-text('下载')",
        "button:has-text('下载')",
        # Traditional Chinese (item 19 — Lark sometimes renders 下載)
        "div[role='dialog'] button.ud__button--filled:has-text('下載')",
        "div[role='dialog'] button:has-text('下載')",
        "button.ud__button--filled:has-text('下載')",
        "button:has-text('下載')",
        # English variants
        "div[role='dialog'] button.ud__button--filled:has-text('Download')",
        "div[role='dialog'] button:has-text('Download')",
        "button.ud__button--filled:has-text('Download')",
        "button:has-text('Download')",
        # ARIA / data-testid fallbacks
        "div[role='dialog'] button[aria-label*='download' i]",
        "button[aria-label*='download' i]",
        "div[role='dialog'] button[data-testid*='download' i]",
        "button[data-testid*='download' i]",
        # Regex-based final fallback
        "button >> text=/^(下载|下載|Download)$/i",
    ]

    def __init__(self, script_dir):
        super().__init__()
        self._cancel_event = threading.Event()
        self.script_dir = (
            script_dir
            if script_dir and os.path.isdir(script_dir) and not is_drive_root(script_dir)
            else resolve_script_dir()
        )
        self.profile_dir = os.path.join(chrome_profile_dir(self.script_dir), "lark")
        self.download_dir = downloads_dir(self.script_dir)
        self.backup_dir = backups_dir(self.script_dir)
        self.downloaded_path = ""
        self.downloaded_paths = []
        self.defer_excel_calculation = False

    def emit_progress(self, message):
        self._check_cancelled()
        print(message)
        self.progress.emit(message)

    def emit_stage_progress(self, stage_id, percent):
        """Emit a stable stage identity; presentation belongs to the desktop UI."""
        self._check_cancelled()
        self.progress.emit(f"__STAGE_ID__|{stage_id}|{percent}")

    def stop(self):
        self._cancel_event.set()
        self.requestInterruption()

    def _check_cancelled(self):
        if self._cancel_event.is_set() or self.isInterruptionRequested():
            raise SourceRefreshCancelled("source refresh cancelled")
        capture = getattr(self, "capture", None)
        if capture is not None:
            capture.check()

    def _wait(self, seconds):
        self._check_cancelled()
        self._cancel_event.wait(seconds)
        self._check_cancelled()

    def _acquire_refresh_lock(self, lock, timeout=600):
        deadline = time.monotonic() + timeout
        while True:
            self._check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if lock.acquire(timeout=min(0.1, remaining)):
                if self._cancel_event.is_set() or self.isInterruptionRequested():
                    lock.release()
                    self._check_cancelled()
                return True

    def notify_lark_login_required(self, message):
        self.emit_progress(message)
        self.require_login_signal.emit()

    def run(self):
        try:
            os.makedirs(self.profile_dir, exist_ok=True)
            os.makedirs(self.download_dir, exist_ok=True)
            os.makedirs(self.backup_dir, exist_ok=True)

            with sync_playwright() as p:
                try:
                    self.emit_stage_progress("fetching_latest", 5)
                    self.emit_progress("正在后台隐藏模式更新飞书数据源...")
                    self.downloaded_paths = self.export_lark_data_with_browser(p, headless=True)
                except LarkLoginRequiredError:
                    self.emit_progress("检测到飞书登录已失效，正在打开浏览器供您登录...")
                    self.require_login_signal.emit()
                    self.downloaded_paths = self.export_lark_data_with_browser(p, headless=False)

            target_path = "business_api:source_transactions"
            self.emit_stage_progress("organizing_analysis", 60)
            construction_path = self.downloaded_paths[0] if self.downloaded_paths else ""
            payment_path = self.downloaded_paths[1] if len(self.downloaded_paths) > 1 else ""
            self.merge_export_into_workbook(
                construction_path,
                target_path,
                source_sheet_name=LARK_SOURCE_SHEET_NAME,
                target_sheet_name=LARK_TARGET_SHEET_NAME,
                max_col=LARK_EXPORT_MAX_COL,
                fill_geturl=True,
            )
            self.merge_export_into_workbook(
                payment_path,
                target_path,
                source_sheet_name=PAYMENT_TARGET_SHEET_NAME,
                target_sheet_name=PAYMENT_TARGET_SHEET_NAME,
                max_col=PAYMENT_EXPORT_MAX_COL,
                fill_geturl=False,
                allow_first_source_sheet=True,
                require_data_rows=False,
            )
            self.remove_downloaded_file()
            self.emit_stage_progress("presenting_data", 92)
            self.succeeded.emit(target_path, construction_path)
        except SourceRefreshCancelled:
            return
        except Exception as e:
            if self._cancel_event.is_set() or self.isInterruptionRequested():
                return
            message = str(e)
            print(f"飞书数据源更新失败: {message}")
            self.failed.emit(message)


class SingleLarkSourceRefreshWorker(LarkDataRefreshWorker):
    """Refresh one Feishu/Lark source sheet independently."""

    succeeded = pyqtSignal(str, str, str)  # source_key, target_path, downloaded_path
    failed = pyqtSignal(str, str)  # source_key, error

    def __init__(
        self,
        script_dir,
        *,
        source_key,
        export_url,
        expected_url_marker,
        prefix,
        page_label,
        login_message,
        timeout_debug_name,
        download_range_table_name,
        source_sheet_name,
        target_sheet_name,
        max_col,
        fill_geturl=False,
        allow_first_source_sheet=False,
        require_data_rows=True,
        select_download_range=True,
        download_range_scope="current_table",
        import_adapter=None,
        defer_import=False,
        capture_factory=None,
    ):
        super().__init__(script_dir)
        self.source_key = source_key
        self.export_url = export_url
        self.expected_url_marker = expected_url_marker
        self.prefix = prefix
        self.page_label = page_label
        self.login_message = login_message
        self.timeout_debug_name = timeout_debug_name
        self.download_range_table_name = download_range_table_name
        self.source_sheet_name = source_sheet_name
        self.target_sheet_name = target_sheet_name
        self.max_col = max_col
        self.fill_geturl = fill_geturl
        self.allow_first_source_sheet = allow_first_source_sheet
        self.require_data_rows = require_data_rows
        self.select_download_range = select_download_range
        self.download_range_scope = download_range_scope
        self.import_adapter = import_adapter
        self.defer_import = bool(defer_import)
        self.capture_factory = capture_factory
        self.capture = None

    def run(self):
        try:
            if self.capture_factory is not None:
                self.capture = self.capture_factory()
                self.download_dir = self.capture.download_dir
            os.makedirs(self.profile_dir, exist_ok=True)
            os.makedirs(self.download_dir, exist_ok=True)
            os.makedirs(self.backup_dir, exist_ok=True)
            with sync_playwright() as p:
                try:
                    self.emit_stage_progress("fetching_latest", 5)
                    self.emit_progress(f"正在后台隐藏模式更新 {self.page_label}...")
                    downloaded_path = self.export_lark_excel_with_source_browser(p, headless=True)
                except LarkLoginRequiredError:
                    self.emit_progress(
                        f"检测到 {self.page_label} 需要飞书登录，正在打开浏览器供您登录..."
                    )
                    self.require_login_signal.emit()
                    downloaded_path = self.export_lark_excel_with_source_browser(p, headless=False)
            if self.capture is not None:
                self.capture.bind_file(downloaded_path)
            target_path = workbook_path(self.script_dir)
            self.emit_stage_progress("preparing_cloud_preview", 70)
            if not self.defer_import:
                report = ingest_source_artifact_for_root(
                    self.source_key,
                    downloaded_path,
                    self.script_dir,
                    import_adapter=self.import_adapter,
                )
                if not report.ok:
                    raise RuntimeError("; ".join(report.errors))
                self.emit_progress(
                    f"{self.page_label} 已上传云端导入：{report.rows_imported} 行。"
                )
            self.emit_stage_progress("awaiting_display_refresh", 95)
            self.succeeded.emit(self.source_key, target_path, downloaded_path)
        except SourceRefreshCancelled:
            self._close_capture("cancelled")
            return
        except Exception as e:
            self._close_capture("failed")
            if self._cancel_event.is_set() or self.isInterruptionRequested():
                return
            message = str(e)
            print(f"{self.page_label} 更新失败: {message}")
            self.failed.emit(self.source_key, message)

    def _close_capture(self, status):
        if self.capture is not None:
            try:
                self.capture.close(status)
            except Exception:
                self.capture.stop_heartbeat()

    def export_lark_excel_with_source_browser(self, playwright, headless):
        context = None
        lock_acquired = False
        try:
            self.emit_progress("正在等待飞书浏览器 Profile 空闲...")
            lock_acquired = self._acquire_refresh_lock(LARK_BROWSER_PROFILE_LOCK)
            if not lock_acquired:
                raise RuntimeError("等待飞书浏览器 Profile 空闲超时，请稍后重试。")
            context = launch_persistent(
                playwright,
                user_data_dir=self.profile_dir,
                headless=headless,
                accept_downloads=True,
                viewport={"width": 1366, "height": 900},
                locale="zh-CN",
            )
            page = context.pages[0] if context.pages else context.new_page()
            return self.export_lark_excel(
                page,
                interactive_login=not headless,
                export_url=self.export_url,
                expected_url_marker=self.expected_url_marker,
                prefix=self.prefix,
                page_label=self.page_label,
                login_message=self.login_message,
                timeout_debug_name=self.timeout_debug_name,
                download_range_table_name=self.download_range_table_name,
                select_download_range=self.select_download_range,
                download_range_scope=self.download_range_scope,
            )
        finally:
            if context:
                try:
                    context.close()
                except Exception:
                    pass
            if lock_acquired:
                LARK_BROWSER_PROFILE_LOCK.release()


class SpeedLarkRefreshWorker(SingleLarkSourceRefreshWorker):
    # Exporting every table is materially slower than exporting one visible
    # table.  Lark keeps the page in its "exporting document" state while it
    # assembles the workbook, so the ordinary single-table download budget can
    # expire before a download event exists.
    DOWNLOAD_TIMEOUT_MS = 300_000

    def __init__(self, script_dir, *, import_adapter=None, defer_import=False, capture_factory=None):
        super().__init__(
            script_dir,
            source_key=SOURCE_SPEED_LARK,
            export_url=LARK_BASE_EXPORT_URL,
            expected_url_marker=LARK_BASE_ID,
            prefix="lark_export",
            page_label="Construction Cost Request",
            login_message="检测到需要登录，请在弹出的浏览器中完成飞书登录，以便导出 Construction Cost Request。",
            timeout_debug_name="login_or_bitable_timeout",
            download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME,
            source_sheet_name=LARK_SOURCE_SHEET_NAME,
            target_sheet_name=LARK_TARGET_SHEET_NAME,
            max_col=LARK_EXPORT_MAX_COL,
            fill_geturl=True,
            download_range_scope="all_tables",
            import_adapter=import_adapter,
            defer_import=defer_import,
            capture_factory=capture_factory,
        )


class PaymentLarkRefreshWorker(SingleLarkSourceRefreshWorker):
    def __init__(self, script_dir, *, import_adapter=None, defer_import=False, capture_factory=None):
        super().__init__(
            script_dir,
            source_key=SOURCE_PAYMENT_LARK,
            export_url=PAYMENT_BASE_EXPORT_URL,
            expected_url_marker=PAYMENT_BASE_ID,
            prefix="payment_request_2026_export",
            page_label="Payment Request 2026",
            login_message="检测到需要登录，请在弹出的浏览器中完成飞书登录，以便导出 Payment Request 2026。",
            timeout_debug_name="payment_request_2026_timeout",
            download_range_table_name=PAYMENT_DOWNLOAD_RANGE_TABLE_NAME,
            source_sheet_name=PAYMENT_TARGET_SHEET_NAME,
            target_sheet_name=PAYMENT_TARGET_SHEET_NAME,
            max_col=PAYMENT_EXPORT_MAX_COL,
            fill_geturl=True,
            allow_first_source_sheet=True,
            require_data_rows=False,
            select_download_range=False,
            import_adapter=import_adapter,
            defer_import=defer_import,
            capture_factory=capture_factory,
        )

    def export_lark_data_with_browser(self, playwright, headless):
        context = None
        try:
            context = launch_persistent(
                playwright,
                user_data_dir=self.profile_dir,
                headless=headless,
                accept_downloads=True,
                viewport={"width": 1366, "height": 900},
                locale="zh-CN",
            )
            page = context.pages[0] if context.pages else context.new_page()
            construction_path = self.export_lark_excel(page, interactive_login=not headless)
            self.emit_progress("Construction Cost Request 已导出，继续导出 Payment Request 2026...")
            payment_page = context.new_page()
            payment_path = self.export_lark_excel(
                payment_page,
                interactive_login=not headless,
                export_url=PAYMENT_BASE_EXPORT_URL,
                expected_url_marker=PAYMENT_BASE_ID,
                prefix="payment_request_2026_export",
                page_label="Payment Request 2026",
                login_message="检测到需要登录，请在弹出的浏览器中完成飞书登录，以便导出 Payment Request 2026。",
                timeout_debug_name="payment_request_2026_timeout",
                download_range_table_name=PAYMENT_DOWNLOAD_RANGE_TABLE_NAME,
                select_download_range=False,
            )
            return [construction_path, payment_path]
        finally:
            if context:
                try:
                    context.close()
                except Exception:
                    pass

    def export_lark_excel_with_browser(self, playwright, headless):
        context = None
        try:
            context = launch_persistent(
                playwright,
                user_data_dir=self.profile_dir,
                headless=headless,
                accept_downloads=True,
                viewport={"width": 1366, "height": 900},
                locale="zh-CN",
            )
            page = context.pages[0] if context.pages else context.new_page()
            return self.export_lark_excel(page, interactive_login=not headless)
        finally:
            if context:
                try:
                    context.close()
                except Exception:
                    pass

    def is_login_page(self, page):
        current_url = page.url.lower()
        if "passport.larksuite.com" in current_url or "login" in current_url:
            return True
        login_indicators = [
            'text="登录"',
            'text="扫码登录"',
            'text="继续使用飞书"',
            'text="Continue with Lark"',
            "input[placeholder*='手机号']",
            "input[placeholder*='Phone']",
            "input[type='password']",
        ]
        for selector in login_indicators:
            try:
                if page.locator(selector).first.is_visible(timeout=500):
                    return True
            except Exception:
                continue
        return False

    def wait_for_bitable_ready(
        self, page, timeout=300, interactive_login=True, expected_url_marker=LARK_BASE_ID
    ):
        # G1(owner 2026-06-23): 后台 headless 时没有真人登录, 页面要么很快就绪, 要么是网络/代理连不上
        # → 用更短的等待(60s), 别傻等 5 分钟; 交互登录(等真人扫码)才保留长等待。
        content_timeout = timeout if interactive_login else min(timeout, 60)
        deadline = time.time() + content_timeout
        ready_selectors = [
            ".bitable-toolbar",
            ".more-btn",
            "[class*='bitable']",
            "[class*='Bitable']",
            "button:has-text('更多')",
            "button:has-text('More')",
            "text=/导出/",
            "text=/Export/i",
        ]
        while time.time() < deadline:
            self._check_cancelled()
            try:
                page.wait_for_load_state("domcontentloaded", timeout=3000)
            except Exception:
                pass
            cur = page.url or ""
            # G1: 页面落到 chrome 错误页 = 连不上飞书服务器 → 立刻报真因, 别再傻等/误判成页面改版。
            if cur.startswith("chrome-error://"):
                raise LarkPageUnreachableError(
                    "无法连接飞书服务器(页面加载失败), 多为网络或代理问题, 请检查网络后重试。"
                )
            if self.is_login_page(page):
                if not interactive_login:
                    raise LarkLoginRequiredError("飞书需要重新登录。")
                self._wait(1)
                continue
            for selector in ready_selectors:
                try:
                    if page.locator(selector).first.is_visible(timeout=800):
                        return True
                except Exception:
                    continue
            # G1: URL 命中也要确认页面**真有内容**——空白转圈(body 为空)不算就绪, 否则会被
            # 误判为加载完成, 然后接着报"找不到更多按钮", 把"连不上"的真因藏起来。
            if expected_url_marker and expected_url_marker in cur:
                try:
                    body_txt = page.locator("body").inner_text(timeout=500) or ""
                except Exception:
                    body_txt = ""
                if len(body_txt.strip()) >= 15:
                    return True
            self._wait(1)
        return False

    def wait_for_first_visible(self, page, selectors, timeout=10000):
        deadline = time.time() + timeout / 1000
        last_error = None
        while time.time() < deadline:
            self._check_cancelled()
            for selector in selectors:
                try:
                    locator = page.locator(selector).first
                    locator.wait_for(state="visible", timeout=800)
                    return locator
                except Exception as e:
                    last_error = e
            self._wait(0.2)
        raise RuntimeError(f"等待页面元素超时: {selectors[0]} ({last_error})")

    def click_first_visible(self, page, selectors, timeout=10000, description="页面元素"):
        deadline = time.time() + timeout / 1000
        last_error = None
        while time.time() < deadline:
            self._check_cancelled()
            for selector in selectors:
                try:
                    locator = page.locator(selector).first
                    locator.wait_for(state="visible", timeout=800)
                    locator.scroll_into_view_if_needed(timeout=3000)
                    locator.click(timeout=5000)
                    self.emit_progress(f"已点击{description}。")
                    return locator
                except Exception as e:
                    last_error = e
            self._wait(0.2)
        raise RuntimeError(f"点击{description}失败: {last_error}")

    def export_lark_excel(
        self,
        page,
        interactive_login=True,
        export_url=LARK_BASE_EXPORT_URL,
        expected_url_marker=LARK_BASE_ID,
        prefix="lark_export",
        page_label="飞书多维表格",
        login_message="检测到需要登录，请在弹出的浏览器中完成飞书登录。",
        timeout_debug_name="login_or_bitable_timeout",
        download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME,
        select_download_range=True,
        download_range_scope="current_table",
    ):
        self.emit_stage_progress("fetching_latest", 10)
        self.emit_progress(f"正在打开{page_label}...")
        page.goto(export_url, wait_until="domcontentloaded", timeout=60000)

        if self.is_login_page(page):
            if not interactive_login:
                raise LarkLoginRequiredError("飞书需要重新登录。")
            self.notify_lark_login_required(login_message)

        if not self.wait_for_bitable_ready(
            page,
            interactive_login=interactive_login,
            expected_url_marker=expected_url_marker,
        ):
            self.capture_debug(page, timeout_debug_name)
            # G1: 走到这里 = 页面始终没出内容(常见真因=网络/代理连不上飞书, 或需要重新登录),
            # 别再笼统说"账号权限"误导排查。
            raise RuntimeError(
                f"{page_label}页面始终未加载出来(多为网络/代理连不上飞书, 或需重新登录)，请检查网络后重试。"
            )

        self.emit_progress("飞书页面已就绪，准备打开导出菜单...")
        self.emit_stage_progress("fetching_latest", 25)
        self.open_export_menu(page)
        self.configure_download_modal(
            page,
            download_range_table_name=download_range_table_name,
            select_download_range=select_download_range,
            download_range_scope=download_range_scope,
        )
        return self.download_export_file(page, prefix=prefix)

    def open_export_menu(self, page):
        export_item = self.open_more_menu_and_find_export_item(page)
        if export_item is None:
            self.click_first_visible(
                page, self.EXCEL_CSV_SELECTORS, timeout=10000, description="Excel/CSV 文件"
            )
            return
        export_item.scroll_into_view_if_needed(timeout=3000)
        submenu_visible = False
        for action_name, action in [
            ("悬停导出菜单", lambda: export_item.hover(timeout=5000)),
            ("点击导出菜单", lambda: export_item.click(timeout=5000)),
            ("模拟鼠标事件", lambda: self.dispatch_mouse_events(export_item)),
        ]:
            try:
                action()
                self.emit_progress(f"{action_name}完成，正在等待 Excel/CSV 子菜单...")
                try:
                    self.wait_for_first_visible(page, self.EXCEL_CSV_SELECTORS, timeout=8000)
                except Exception:
                    try:
                        self.wait_for_first_visible(
                            page,
                            ['text="下载设置"', 'text="Download settings"', "div[role='dialog']"],
                            timeout=1500,
                        )
                        self.emit_progress("导出点击后已直接出现下载设置弹窗。")
                        return
                    except Exception:
                        raise
                submenu_visible = True
                break
            except Exception:
                continue

        if not submenu_visible:
            self.capture_debug(page, "export_submenu_missing")
            raise RuntimeError(
                "已找到“导出”菜单，但未能展开 Excel/CSV 子菜单，可能是飞书页面结构变化。"
            )

        self.click_first_visible(
            page, self.EXCEL_CSV_SELECTORS, timeout=10000, description="Excel/CSV 文件"
        )

    def open_more_menu_and_find_export_item(self, page):
        try:
            return self.wait_for_first_visible(page, self.EXPORT_ITEM_SELECTORS, timeout=1500)
        except Exception:
            pass

        handled, export_item = self.open_semantic_header_more_and_find_export(page)
        if handled:
            return export_item

        more_candidates = self.wait_for_visible_more_candidates(page)
        if not more_candidates:
            self.capture_debug(page, "more_button_missing")
            raise RuntimeError(
                "未找到可点击的“更多/三点”按钮，可能是飞书页面结构变化或账号无权限。"
            )

        last_error = None
        for candidate in more_candidates:
            selector = candidate["selector"]
            index = candidate["index"]
            attempts = 3 if index == 0 else 2
            for attempt in range(1, attempts + 1):
                try:
                    locator = page.locator(selector).nth(index)
                    locator.scroll_into_view_if_needed(timeout=3000)
                    locator.click(timeout=5000)
                    self.emit_progress(
                        f"已尝试点击更多按钮候选: {selector} #{index + 1}（第 {attempt} 次）"
                    )
                    time.sleep(1.5)

                    try:
                        self.wait_for_first_visible(page, self.EXCEL_CSV_SELECTORS, timeout=3500)
                        self.emit_progress("更多菜单中已直接出现 Excel/CSV 选项。")
                        return None
                    except Exception:
                        pass

                    export_item = self.find_export_menu_item(page)
                    if export_item:
                        return export_item

                    export_item = self.open_nested_more_menu_and_find_export(page)
                    if export_item:
                        return export_item

                    try:
                        return self.wait_for_first_visible(
                            page, self.EXPORT_ITEM_SELECTORS, timeout=6000
                        )
                    except Exception as e:
                        last_error = e
                        time.sleep(1)
                        continue
                except Exception as e:
                    last_error = e
                    time.sleep(1)
                    continue

        self.capture_debug(page, "export_item_missing")
        raise RuntimeError(
            "已尝试所有可见“更多/三点”按钮，但没有找到“导出/Export”菜单项。"
            f" 可能是当前账号无导出权限或飞书页面结构变化。最后错误: {last_error}"
        )

    def open_semantic_header_more_and_find_export(self, page):
        """Open Lark's document-header menu without a drift-prone locator index.

        Lark reorders unrelated ``more`` controls while the Base page hydrates.
        Re-resolving a previously observed ``selector + nth`` can therefore
        click an AI/sidebar control instead of the document-header menu.  Bind
        each attempt to the visible header ``MoreOutlined`` element itself and
        use a DOM click because Lark's handler can keep Playwright's actionability
        click pending even after the menu has opened.
        """

        script = """
() => {
    const visible = (element) => {
        if (!element) return false;
        const rect = element.getBoundingClientRect();
        const style = window.getComputedStyle(element);
        return rect.width > 0 && rect.height > 0 &&
            style.display !== 'none' && style.visibility !== 'hidden';
    };
    const matches = Array.from(document.querySelectorAll('svg[data-icon="MoreOutlined"]'))
        .map((icon) => icon.closest('button,[role="button"]'))
        .filter((button) => button && visible(button))
        .map((button) => ({ button, rect: button.getBoundingClientRect() }))
        .filter(({ rect }) => rect.top < 80 &&
            rect.left > window.innerWidth * 0.55 && rect.right <= window.innerWidth);
    matches.sort((left, right) =>
        left.rect.top - right.rect.top || right.rect.left - left.rect.left
    );
    return matches.length ? matches[0].button : null;
}
"""
        for attempt in range(1, 4):
            try:
                handle = page.evaluate_handle(script)
                element = handle.as_element()
                if not element:
                    time.sleep(0.5)
                    continue
                element.evaluate("button => button.click()")
                self.emit_progress(
                    f"已按顶栏 MoreOutlined 语义打开更多菜单（第 {attempt} 次）"
                )
                time.sleep(1.0)
                try:
                    self.wait_for_first_visible(
                        page, self.EXCEL_CSV_SELECTORS, timeout=2500
                    )
                    self.emit_progress("更多菜单中已直接出现 Excel/CSV 选项。")
                    return True, None
                except Exception:
                    pass
                export_item = self.find_export_menu_item(page, timeout=3500)
                if export_item:
                    return True, export_item
                export_item = self.open_nested_more_menu_and_find_export(page)
                if export_item:
                    return True, export_item
            except Exception:
                pass
            time.sleep(0.75)
        return False, None

    def find_export_menu_item(self, page, timeout=3000):
        deadline = time.time() + timeout / 1000
        while time.time() < deadline:
            handle = self.find_menu_item_handle_by_text(page, ["导出", "导出为", "Export"])
            if handle:
                return handle
            time.sleep(0.2)
        return None

    def find_menu_item_handle_by_text(self, page, labels):
        script = """
(labels) => {
    const normalize = (text) => String(text || '').replace(/\\s+/g, ' ').trim();
    const targetLabels = labels.map(normalize);
    const visible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
    };
    const menuRootSelector = [
        '[role="menu"]',
        '[role="listbox"]',
        '.ud__dropdown-menu',
        '[class*="dropdown"]',
        '[class*="menu"]',
        '[class*="popover"]',
        '[class*="Popup"]',
        '[class*="popup"]'
    ].join(',');
    const menuRoots = Array.from(document.querySelectorAll(menuRootSelector)).filter(visible);
    const roots = menuRoots.length ? menuRoots : [document.body];
    const clickableSelector = [
        '[role="menuitem"]',
        '[role="option"]',
        'li',
        'button',
        'div[class*="item"]',
        'div[class*="menu"]',
        'div[class*="dropdown"]'
    ].join(',');

    for (const root of roots) {
        const candidates = Array.from(root.querySelectorAll(clickableSelector)).filter(visible);
        for (const candidate of candidates) {
            const text = normalize(candidate.innerText || candidate.textContent || '');
            if (!targetLabels.includes(text)) continue;
            return candidate;
        }
    }
    return null;
}
"""
        try:
            handle = page.evaluate_handle(script, labels)
            element = handle.as_element()
            if element:
                text = clean_text(element.evaluate("(el) => el.innerText || el.textContent || ''"))
                self.emit_progress(f"已精确定位飞书菜单项: {text}")
                return element
        except Exception:
            pass
        return None

    def open_nested_more_menu_and_find_export(self, page):
        more_item = self.find_menu_item_handle_by_text(page, ["更多", "More"])
        if not more_item:
            return None
        for action_name, action in [
            ("悬停更多子菜单", lambda: more_item.hover(timeout=3000)),
            ("点击更多子菜单", lambda: more_item.click(timeout=3000)),
            ("模拟更多子菜单鼠标事件", lambda: self.dispatch_mouse_events(more_item)),
        ]:
            try:
                action()
                self.emit_progress(f"{action_name}完成，正在查找导出菜单项...")
                export_item = self.find_export_menu_item(page, timeout=2500)
                if export_item:
                    return export_item
            except Exception:
                continue
        return None

    def collect_visible_more_candidates(self, page):
        candidates = []
        seen = set()
        for selector in self.MORE_BUTTON_SELECTORS:
            try:
                locators = page.locator(selector)
                count = min(locators.count(), 30)
            except Exception:
                continue
            for index in range(count):
                try:
                    locator = locators.nth(index)
                    if not locator.is_visible(timeout=250):
                        continue
                    box = locator.bounding_box(timeout=1000)
                    if not box or box.get("width", 0) <= 0 or box.get("height", 0) <= 0:
                        continue
                    key = (
                        round(box.get("x", 0)),
                        round(box.get("y", 0)),
                        round(box.get("width", 0)),
                        round(box.get("height", 0)),
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    candidates.append({"selector": selector, "index": index, "box": box})
                except Exception:
                    continue

        # The toolbar more button is usually in the upper-right area; try those candidates first.
        candidates.sort(key=lambda item: (item["box"].get("y", 0), -item["box"].get("x", 0)))
        return candidates

    def wait_for_visible_more_candidates(self, page, timeout=30000):
        """Wait for Lark's export toolbar to finish hydrating.

        The Base document body can be readable before the navigation toolbar is
        interactive.  Treating that intermediate paint as export-ready caused
        intermittent false ``more_button_missing`` failures even though the
        button appeared moments later in the captured failure screenshot.  The
        Lark icon identity is stable before its optional ``more-btn`` class is
        attached, so candidate discovery prefers that semantic identity and
        gives this one navigation control a bounded hydration budget.
        """

        deadline = time.time() + timeout / 1000
        while time.time() < deadline:
            candidates = self.collect_visible_more_candidates(page)
            if candidates:
                return candidates
            time.sleep(0.25)
        return []

    def dispatch_mouse_events(self, locator):
        locator.evaluate(
            """
            (element) => {
                element.scrollIntoView({ block: 'center', inline: 'center' });
                const rect = element.getBoundingClientRect();
                const options = {
                    bubbles: true,
                    cancelable: true,
                    composed: true,
                    clientX: rect.left + rect.width / 2,
                    clientY: rect.top + rect.height / 2
                };
                for (const eventName of ['mouseover', 'mouseenter', 'mousemove']) {
                    element.dispatchEvent(new MouseEvent(eventName, options));
                }
            }
            """
        )

    def configure_download_modal(
        self,
        page,
        download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME,
        select_download_range=True,
        download_range_scope="current_table",
    ):
        try:
            self.wait_for_first_visible(
                page,
                ['text="下载设置"', 'text="Download settings"', "div[role='dialog']"],
                timeout=15000,
            )
        except Exception as exc:
            self.capture_debug(page, "download_modal_missing")
            raise RuntimeError("未检测到“下载设置”弹窗。") from exc

        for selector in [
            "label:has-text('Excel')",
            "div[role='radio']:has-text('Excel')",
            'text="Excel"',
        ]:
            try:
                option = page.locator(selector).first
                if option.is_visible(timeout=1000):
                    option.click(timeout=3000)
                    break
            except Exception:
                continue

        if not select_download_range:
            self.emit_progress("下载设置弹窗已出现，使用默认数据范围直接下载。")
            return

        if download_range_scope == "all_tables":
            self.select_all_tables_data_range(
                page, download_range_table_name=download_range_table_name
            )
        else:
            self.select_current_table_all_data_range(
                page, download_range_table_name=download_range_table_name
            )

    def select_all_tables_data_range(
        self, page, download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME
    ):
        self.emit_progress("正在选择下载的数据范围...")
        if not self.open_download_range_dropdown(
            page, download_range_table_name=download_range_table_name
        ):
            self.capture_debug(page, "download_range_dropdown_missing")
            raise RuntimeError("未能打开“下载的数据范围”下拉框。")

        time.sleep(0.5)
        if self.click_option_by_subtitle(page, self.ALL_TABLES_RANGE_SUBTITLES):
            self.emit_progress("已在下载范围下拉框选择全部数据表。")
            return

        self.capture_debug(page, "download_all_tables_option_missing")
        raise RuntimeError(
            "已打开“下载的数据范围”下拉框，但未找到“全部数据表”选项。"
        )

    def select_current_table_all_data_range(
        self, page, download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME
    ):
        self.emit_progress("正在选择下载的数据范围...")
        if not self.open_download_range_dropdown(
            page, download_range_table_name=download_range_table_name
        ):
            self.capture_debug(page, "download_range_dropdown_missing")
            raise RuntimeError("未能打开“下载的数据范围”下拉框。")

        time.sleep(0.5)
        try:
            self.click_first_visible(
                page,
                self.DOWNLOAD_RANGE_SELECTORS,
                timeout=8000,
                description="当前数据表的全部数据",
            )
            return
        except Exception:
            pass

        if self.click_option_by_subtitle(page, self.CURRENT_TABLE_RANGE_SUBTITLES):
            self.emit_progress("已通过文本回溯选择当前数据表的全部数据。")
            return

        self.capture_debug(page, "download_range_option_missing")
        raise RuntimeError("已打开“下载的数据范围”下拉框，但未找到“当前数据表的全部数据”选项。")

    def open_download_range_dropdown(
        self, page, download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME
    ):
        for selector in self.DOWNLOAD_RANGE_DROPDOWN_SELECTORS:
            try:
                locators = page.locator(selector)
                count = min(locators.count(), 20)
            except Exception:
                continue
            for index in range(count):
                try:
                    locator = locators.nth(index)
                    if not locator.is_visible(timeout=500):
                        continue
                    text = clean_text(locator.inner_text(timeout=1000))
                    unique_semantic_combobox = (
                        selector in self.SEMANTIC_DOWNLOAD_RANGE_DROPDOWN_SELECTORS
                        and count == 1
                    )
                    if (
                        download_range_table_name
                        and download_range_table_name not in text
                        and not unique_semantic_combobox
                    ):
                        continue
                    locator.scroll_into_view_if_needed(timeout=3000)
                    locator.click(timeout=5000)
                    self.emit_progress("已打开下载的数据范围下拉框。")
                    return True
                except Exception:
                    continue

        return self.click_range_dropdown_by_label(
            page, download_range_table_name=download_range_table_name
        )

    def click_range_dropdown_by_label(
        self, page, download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME
    ):
        script = """
(optionKeys) => {
    const labelKeys = ['下载的数据范围', 'Data range'];
    const visible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
    };
    const clickElement = (el) => {
        const rect = el.getBoundingClientRect();
        const options = {
            bubbles: true,
            cancelable: true,
            composed: true,
            clientX: rect.left + rect.width / 2,
            clientY: rect.top + rect.height / 2
        };
        el.scrollIntoView({ block: 'center', inline: 'center' });
        for (const eventName of ['mouseover', 'mousedown', 'mouseup', 'click']) {
            el.dispatchEvent(new MouseEvent(eventName, options));
        }
        return true;
    };
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null);
    let node;
    while ((node = walker.nextNode())) {
        const text = (node.nodeValue || '').trim();
        if (!labelKeys.some((key) => text.includes(key))) continue;
        let container = node.parentElement;
        for (let depth = 0; depth < 6 && container; depth += 1) {
            let sibling = container.nextElementSibling;
            for (let hops = 0; hops < 8 && sibling; hops += 1) {
                const siblingText = (sibling.innerText || '').trim();
                const siblingRole = sibling.getAttribute('role') || '';
                if (visible(sibling) && (
                    optionKeys.some((key) => siblingText.includes(key)) ||
                    siblingRole === 'combobox' ||
                    sibling.getAttribute('aria-haspopup') === 'listbox'
                )) {
                    return clickElement(sibling);
                }
                const child = Array.from(sibling.querySelectorAll('div, button, [role="combobox"], [aria-haspopup="listbox"], [class*="select"], [class*="dropdown"]'))
                    .find((el) => visible(el) && (
                        optionKeys.some((key) => (el.innerText || '').includes(key)) ||
                        el.getAttribute('role') === 'combobox' ||
                        el.getAttribute('aria-haspopup') === 'listbox'
                    ));
                if (child) return clickElement(child);
                sibling = sibling.nextElementSibling;
            }
            container = container.parentElement;
        }
    }
    return false;
}
"""
        try:
            clicked = page.evaluate(
                script, [download_range_table_name] if download_range_table_name else []
            )
            if clicked:
                self.emit_progress("已通过标签定位打开下载的数据范围下拉框。")
            return bool(clicked)
        except Exception:
            return False

    def click_option_by_subtitle(self, page, subtitles):
        script = """
(subtitles) => {
    const visible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
    };
    const clickElement = (el) => {
        const rect = el.getBoundingClientRect();
        const options = {
            bubbles: true,
            cancelable: true,
            composed: true,
            clientX: rect.left + rect.width / 2,
            clientY: rect.top + rect.height / 2
        };
        el.scrollIntoView({ block: 'center', inline: 'center' });
        for (const eventName of ['mouseover', 'mousedown', 'mouseup', 'click']) {
            el.dispatchEvent(new MouseEvent(eventName, options));
        }
        return true;
    };
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null);
    let node;
    while ((node = walker.nextNode())) {
        const text = (node.nodeValue || '').replace(/\\s+/g, ' ').trim();
        if (!subtitles.some((subtitle) => text === subtitle)) continue;
        let clickable = node.parentElement;
        for (let depth = 0; depth < 8 && clickable; depth += 1) {
            const itemText = (clickable.innerText || '').trim();
            const role = clickable.getAttribute('role') || '';
            const className = String(clickable.className || '');
            const looksLikeOption = role === 'option' || role === 'menuitem' || /option|item|select|dropdown/i.test(className);
            if (visible(clickable) && itemText.includes(text) && looksLikeOption) {
                return clickElement(clickable);
            }
            clickable = clickable.parentElement;
        }
        if (node.parentElement && visible(node.parentElement)) {
            return clickElement(node.parentElement);
        }
    }
    return false;
}
"""
        try:
            return bool(page.evaluate(script, subtitles))
        except Exception:
            return False

    def click_option_by_title_and_subtitle(self, page, titles, subtitles):
        script = """
(payload) => {
    const titles = payload.titles || [];
    const subtitles = payload.subtitles || [];
    const normalize = (text) => String(text || '').replace(/\\s+/g, ' ').trim();
    const visible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
    };
    const clickElement = (el) => {
        const rect = el.getBoundingClientRect();
        const options = {
            bubbles: true,
            cancelable: true,
            composed: true,
            clientX: rect.left + rect.width / 2,
            clientY: rect.top + rect.height / 2
        };
        el.scrollIntoView({ block: 'center', inline: 'center' });
        for (const eventName of ['mouseover', 'mousedown', 'mouseup', 'click']) {
            el.dispatchEvent(new MouseEvent(eventName, options));
        }
        return true;
    };
    const optionSelector = [
        '[role="option"]',
        '[role="menuitem"]',
        'li',
        'div[class*="option"]',
        'div[class*="item"]',
        'div[class*="select"]',
        'div[class*="dropdown"]'
    ].join(',');
    const candidates = Array.from(document.querySelectorAll(optionSelector)).filter(visible);
    for (const candidate of candidates) {
        const text = normalize(candidate.innerText || candidate.textContent || '');
        if (!text) continue;
        const hasTitle = titles.some((title) => text.includes(title));
        const hasSubtitle = subtitles.some((subtitle) => text.includes(subtitle));
        const isCurrentView = text.includes('当前视图显示的数据') || /current\\s+view/i.test(text);
        const isCurrentTable = text.includes('当前数据表的全部数据') || /current\\s+table/i.test(text);
        if (hasTitle && hasSubtitle && !isCurrentView && !isCurrentTable) {
            return clickElement(candidate);
        }
    }
    return false;
}
"""
        try:
            payload = {"titles": [title for title in titles if title], "subtitles": subtitles}
            return bool(page.evaluate(script, payload))
        except Exception:
            return False

    def download_export_file(self, page, prefix="lark_export"):
        self.emit_progress("正在触发飞书导出下载...")
        download_timeout = int(getattr(self, "DOWNLOAD_TIMEOUT_MS", 90_000))
        try:
            with page.expect_download(timeout=download_timeout) as download_info:
                self.click_first_visible(
                    page, self.DOWNLOAD_BUTTON_SELECTORS, timeout=10000, description="下载按钮"
                )
            download = download_info.value
        except Exception:
            # Lark may finish assembling a large all-tables workbook with its
            # own recoverable "download failed / retry download" banner and no
            # browser download event.  Retry that exact server-provided action
            # once; do not repeat the export request or reopen the modal.
            try:
                with page.expect_download(timeout=download_timeout) as download_info:
                    self.click_first_visible(
                        page,
                        [
                            'text="重新下载"',
                            'text="Retry download"',
                            'text="Download again"',
                        ],
                        timeout=5000,
                        description="重新下载按钮",
                    )
                download = download_info.value
                self.emit_progress("飞书首次下载失败，已通过页面提供的重试入口恢复。")
            except Exception as retry_exc:
                self.capture_debug(page, "download_event_missing")
                raise RuntimeError(
                    "点击下载后未捕获到文件下载事件，且页面重试入口未能恢复下载。"
                ) from retry_exc

        suggested_name = self.safe_filename(download.suggested_filename or f"{prefix}.xlsx")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        save_path = os.path.join(self.download_dir, f"{prefix}_{timestamp}_{uuid.uuid4().hex}_{suggested_name}")
        download.save_as(save_path)
        save_path = self.normalize_downloaded_workbook(save_path, prefix=prefix)
        self.emit_stage_progress("fetching_latest", 55)
        self.emit_progress(f"飞书导出文件已保存: {save_path}")
        return save_path

    def safe_filename(self, filename):
        filename = re.sub(r'[\\/:*?"<>|]+', "_", filename)
        filename = re.sub(r"\s+", " ", filename).strip(" .")
        return filename or "lark_export.xlsx"

    def normalize_downloaded_workbook(self, path, prefix="lark_export"):
        if not os.path.exists(path) or os.path.getsize(path) <= 0:
            raise RuntimeError("飞书导出文件为空或不存在。")
        ext = os.path.splitext(path)[1].lower()
        if ext == ".csv":
            return path
        if ext not in {".xlsx", ".xlsm"}:
            if self.looks_like_csv_file(path):
                new_path = os.path.splitext(path)[0] + ".csv"
                os.replace(path, new_path)
                return new_path
            raise RuntimeError(f"飞书导出的文件格式不是可处理的 Excel/CSV 文件: {ext}")
        try:
            from openpyxl import load_workbook

            wb = load_workbook(path, read_only=True, data_only=False)
            wb.close()
            return path
        except Exception as e:
            csv_like = self.looks_like_csv_file(path)
            if csv_like:
                new_path = os.path.splitext(path)[0] + ".csv"
                os.replace(path, new_path)
                self.emit_progress(
                    f"飞书导出扩展名为 Excel，但内容是 CSV，已按 CSV 处理: {new_path}"
                )
                return new_path
            raise RuntimeError(f"飞书导出文件无法作为 Excel 打开: {e}") from e

    def validate_downloaded_workbook(self, path):
        self.normalize_downloaded_workbook(path)

    def looks_like_csv_file(self, path):
        try:
            with open(path, "rb") as f:
                sample = f.read(4096)
            if sample.startswith(b"PK\x03\x04"):
                return False
            text = sample.decode("utf-8-sig", errors="ignore")
            if "<html" in text.lower() or "<!doctype" in text.lower():
                return False
            result = "," in text or "\t" in text or "\n" in text
            return result
        except Exception:
            return False

    def resolve_workbook_sheet_name(self, workbook, preferred_name, allow_first_sheet=False):
        if preferred_name and preferred_name in workbook.sheetnames:
            return preferred_name
        if allow_first_sheet and workbook.sheetnames:
            return workbook.sheetnames[0]
        expected = preferred_name or "第一个工作表"
        raise RuntimeError(
            f"导出文件中未找到工作表“{expected}”。实际工作表: {', '.join(workbook.sheetnames)}"
        )

    def find_last_source_row(
        self,
        source_path,
        source_sheet_name=LARK_SOURCE_SHEET_NAME,
        max_col=LARK_EXPORT_MAX_COL,
        allow_first_source_sheet=False,
    ):
        if os.path.splitext(source_path)[1].lower() == ".csv":
            rows = self.read_csv_rows(source_path, max_col)
            if rows:
                return len(rows)
            raise RuntimeError(f"CSV 导出文件前 {max_col} 列范围内没有可复制的数据。")
        from openpyxl import load_workbook

        if not source_path or not os.path.exists(source_path):
            raise RuntimeError(f"未找到飞书导出文件: {source_path}")
        wb = load_workbook(source_path, read_only=True, data_only=False)
        try:
            resolved_sheet_name = self.resolve_workbook_sheet_name(
                wb, source_sheet_name, allow_first_source_sheet
            )
            ws = wb[resolved_sheet_name]
            if hasattr(ws, "reset_dimensions"):
                ws.reset_dimensions()
            last_row = 0
            for row_num, row in enumerate(
                ws.iter_rows(min_row=1, max_col=max_col, values_only=True), start=1
            ):
                if any(value not in (None, "") for value in row):
                    last_row = row_num
            if last_row:
                return last_row
            raise RuntimeError(f"导出工作表前 {max_col} 列范围内没有可复制的数据。")
        finally:
            wb.close()

    def read_csv_rows(self, csv_path, max_col):
        last_error = None
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "gbk"):
            try:
                with open(csv_path, newline="", encoding=encoding) as f:
                    rows = []
                    for row in csv.reader(f):
                        values = list(row[:max_col])
                        values += [""] * (max_col - len(values))
                        if any(clean_text(cell) for cell in values):
                            rows.append(values)
                return rows
            except UnicodeDecodeError as e:
                last_error = e
                continue
        raise RuntimeError(f"无法识别 CSV 编码: {last_error}")

    def merge_export_into_workbook(
        self,
        source_path,
        target_path,
        source_sheet_name=LARK_SOURCE_SHEET_NAME,
        target_sheet_name=LARK_TARGET_SHEET_NAME,
        max_col=LARK_EXPORT_MAX_COL,
        fill_geturl=True,
        allow_first_source_sheet=False,
        require_data_rows=True,
        calculate=True,
    ):
        if not os.path.exists(target_path):
            raise RuntimeError(f"未找到目标工作簿: {target_path}")

        last_row = self.find_last_source_row(
            source_path, source_sheet_name, max_col, allow_first_source_sheet
        )
        if require_data_rows and last_row <= 1:
            raise RuntimeError(
                "飞书导出文件只包含表头，没有可导入的数据行。"
                f"为避免覆盖现有数据，本次已中止写入；临时导出文件已保留在: {source_path}"
            )

        backup_path = os.path.join(
            self.backup_dir,
            f"Lark&Ramp_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsm",
        )

        app = None
        source_wb = None
        target_wb = None
        temp_dir = None
        lock_acquired = False
        try:
            self.emit_progress("正在等待 Excel 写入锁...")
            lock_acquired = EXCEL_WRITE_LOCK.acquire(timeout=600)
            if not lock_acquired:
                raise RuntimeError("等待 Excel 写入锁超时，请稍后重试。")
            shutil.copy2(target_path, backup_path)
            self.emit_progress(f"已创建写入前备份: {backup_path}")
            import xlwings as xw  # type: ignore[import-not-found]

            temp_dir = tempfile.mkdtemp(prefix="lark_refresh_")
            local_source_path = os.path.join(temp_dir, os.path.basename(source_path))
            local_target_path = os.path.join(temp_dir, LARK_TARGET_WORKBOOK_NAME)
            shutil.copy2(source_path, local_source_path)
            shutil.copy2(target_path, local_target_path)

            app = xw.App(visible=False, add_book=False)
            app.display_alerts = False
            app.screen_updating = False
            try:
                app.api.DisplayAlerts = False
                app.api.EnableEvents = False
                app.api.AskToUpdateLinks = False
                app.api.AutomationSecurity = 1
                app.api.AlertBeforeOverwriting = False
                app.api.Interactive = False
            except Exception:
                pass

            self.emit_progress("正在打开导出文件和 Lark&Ramp.xlsm...")
            target_wb = app.books.open(local_target_path, update_links=False, read_only=False)
            if getattr(target_wb.api, "ReadOnly", False):
                raise RuntimeError(
                    "目标工作簿当前为只读状态，可能已在 Excel 中打开或被云盘同步锁定。请关闭该工作簿后重试。"
                )

            target_sheet = target_wb.sheets[target_sheet_name]
            used_last_row = max(target_sheet.used_range.last_cell.row, last_row)

            self.emit_stage_progress("organizing_analysis", 68)
            self.emit_progress(f"正在覆盖 {target_sheet_name} 前 {max_col} 列，共 {last_row} 行...")
            target_sheet.range((1, 1), (used_last_row, max_col)).clear_contents()
            if os.path.splitext(local_source_path)[1].lower() == ".csv":
                rows = self.read_csv_rows(local_source_path, max_col)
                target_sheet.range((1, 1), (len(rows), max_col)).value = rows
            else:
                source_wb = app.books.open(local_source_path, update_links=False, read_only=True)
                source_sheet = self.xlwings_sheet(
                    source_wb, source_sheet_name, allow_first_source_sheet
                )
                source_sheet.range((1, 1), (last_row, max_col)).api.Copy(
                    Destination=target_sheet.range("A1").api
                )
                try:
                    app.api.CutCopyMode = False
                except Exception:
                    pass

            if fill_geturl:
                self.fill_missing_geturl_formulas(target_sheet, last_row)
            self.emit_stage_progress("organizing_analysis", 82)
            self.emit_progress("正在保存工作簿..." if not calculate else "正在计算并保存工作簿...")
            # Item 2: every sheet must be fully visible before VBA recalc,
            # otherwise hidden rows silently drop data.
            try:
                for sh in target_wb.sheets:
                    try:
                        sh.api.Visible = -1
                    except Exception:
                        pass
                    try:
                        sh.api.Rows.Hidden = False
                    except Exception:
                        pass
                    try:
                        sh.api.Columns.Hidden = False
                    except Exception:
                        pass
            except Exception:
                pass
            if calculate:
                try:
                    # Full rebuild forces every VBA UDF (e.g. GetURL) to re-evaluate
                    # against the freshly pasted source data.
                    target_wb.api.Application.CalculateFullRebuild()
                except Exception:
                    try:
                        target_wb.api.Application.Calculate()
                    except Exception:
                        pass
                try:
                    target_wb.api.Application.CalculateUntilAsyncQueriesDone()
                except Exception:
                    pass
            self.save_target_workbook(target_wb)
            target_wb.api.Saved = True
            target_wb.api.Close(SaveChanges=False)
            target_wb = None
            shutil.copy2(local_target_path, target_path)
            self.emit_progress("Lark&Ramp.xlsm 已保存。")
        except Exception as e:
            raise RuntimeError(
                f"写入或计算 Lark&Ramp.xlsm 失败，已保留备份 {backup_path}。错误: {e}"
            ) from e
        finally:
            if source_wb:
                try:
                    source_wb.api.Saved = True
                    source_wb.api.Close(SaveChanges=False)
                except Exception:
                    pass
            if target_wb:
                try:
                    target_wb.api.Saved = True
                    target_wb.api.Close(SaveChanges=False)
                except Exception:
                    pass
            if app:
                try:
                    app.api.Interactive = True
                    app.api.DisplayAlerts = False
                    app.quit()
                except Exception:
                    try:
                        app.kill()
                    except Exception:
                        pass
            if temp_dir:
                shutil.rmtree(temp_dir, ignore_errors=True)
            if lock_acquired:
                EXCEL_WRITE_LOCK.release()

    def xlwings_sheet(self, workbook, preferred_name, allow_first_sheet=False):
        if preferred_name:
            try:
                return workbook.sheets[preferred_name]
            except Exception:
                if not allow_first_sheet:
                    raise
        if allow_first_sheet and len(workbook.sheets) > 0:
            return workbook.sheets[0]
        raise RuntimeError(f"导出文件中未找到工作表“{preferred_name}”。")

    def save_target_workbook(self, target_wb):
        try:
            target_wb.api.CheckCompatibility = False
        except Exception:
            pass
        try:
            target_wb.api.Application.DisplayAlerts = False
            target_wb.api.Save()
        except Exception as e:
            raise RuntimeError(
                f"Excel 原地保存失败，请确认 Lark&Ramp.xlsm 未被打开且云盘同步已完成: {e}"
            ) from e
        try:
            target_wb.api.Saved = True
        except Exception:
            pass

    def fill_missing_geturl_formulas(self, target_sheet, last_row):
        self.emit_progress("正在补齐 CL/CM 列 GetURL 公式...")
        for row_num in range(LARK_FORMULA_START_ROW, last_row + 1):
            cl_cell = target_sheet.range(f"CL{row_num}")
            cm_cell = target_sheet.range(f"CM{row_num}")
            cl_formula = cl_cell.formula
            cm_formula = cm_cell.formula
            if not (isinstance(cl_formula, str) and cl_formula.startswith("=")):
                cl_cell.formula = f"=GetURL(AO{row_num})"
            if not (isinstance(cm_formula, str) and cm_formula.startswith("=")):
                cm_cell.formula = f"=GetURL(AP{row_num})"

    def remove_downloaded_file(self):
        paths = self.downloaded_paths or ([self.downloaded_path] if self.downloaded_path else [])
        removed = 0
        for path in paths:
            if path and os.path.exists(path):
                os.remove(path)
                removed += 1
        if removed:
            self.emit_progress("已删除本次飞书临时导出文件。")

    def capture_debug(self, page, name):
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base_path = os.path.join(self.download_dir, f"debug_{timestamp}_{name}")
        try:
            page.screenshot(path=f"{base_path}.png", full_page=True)
        except Exception:
            pass
        try:
            with open(f"{base_path}.html", "w", encoding="utf-8") as f:
                f.write(page.content())
        except Exception:
            pass


# The single-source refactor keeps Payment-specific defaults in
# PaymentLarkRefreshWorker, but the shared Feishu browser/export helpers below
# must remain available to Speed and Ramp workers as well.
for _helper_name, _helper in list(PaymentLarkRefreshWorker.__dict__.items()):
    if _helper_name.startswith("_") or _helper_name == "__init__":
        continue
    if callable(_helper) and not hasattr(LarkDataRefreshWorker, _helper_name):
        setattr(LarkDataRefreshWorker, _helper_name, _helper)
