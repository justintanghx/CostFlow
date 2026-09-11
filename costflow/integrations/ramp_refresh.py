"""Ramp transactions export worker.

Extracted verbatim from ``CostFlow.py``. Subclasses ``LarkDataRefreshWorker``
(shared browser/login plumbing) and additionally drives the Ramp web app plus
the Ramp-link Lark bitable. Heavy imports stay lazy/at module scope as before.
"""

import csv
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import UTC, datetime, timedelta, timezone

import pandas as pd
from playwright.sync_api import sync_playwright
from PyQt6.QtCore import pyqtSignal

from costflow.constants import (
    LARK_TARGET_WORKBOOK_NAME,
    RAMP_EXPORT_MAX_COL,
    RAMP_LINK_DOWNLOAD_RANGE_TABLE_NAME,
    RAMP_LINK_EXPORT_SHEET_NAME,
    RAMP_LINK_POLL_SECONDS,
    RAMP_LINK_POLL_TIMEOUT_SECONDS,
    RAMP_LINK_TABLE_URL,
    RAMP_LINK_TOLERANCE_SECONDS,
    RAMP_PAGE_REFRESH_SECONDS,
    RAMP_PAGE_RESTART_SECONDS,
    RAMP_TARGET_SHEET_NAME,
    RAMP_TRANSACTIONS_URL,
)
from costflow.integrations.lark_refresh import (
    LarkDataRefreshWorker,
    LarkLoginRequiredError,
    SourceRefreshCancelled,
)
from costflow.integrations.source_ingestion import ingest_source_artifact_for_root
from costflow.locks import EXCEL_WRITE_LOCK, LARK_BROWSER_PROFILE_LOCK
from costflow.paths import chrome_profile_dir
from costflow.services.browser_runtime import launch_persistent
from costflow.text_utils import clean_text


class RampDataRefreshWorker(LarkDataRefreshWorker):
    require_action_signal = pyqtSignal(str)

    RAMP_EXPORT_BUTTON_SELECTORS = [
        "button:has-text('Export')",
        "[role='button']:has-text('Export')",
        "button[aria-label*='Export']",
        "[role='button'][aria-label*='Export']",
        "button[title*='Export']",
        "[role='button'][title*='Export']",
        "[data-testid*='export' i]",
        "[data-test*='export' i]",
        'text="Export"',
        "text=/Export/i",
    ]
    RAMP_EXPORT_OPTION_SELECTORS = [
        "button:has-text('CSV')",
        "[role='menuitem']:has-text('CSV')",
        "[role='option']:has-text('CSV')",
        "text=/CSV/i",
        "[role='menuitem']:has-text('Export')",
        "[role='menuitem']:has-text('Download')",
        "button:has-text('Download')",
        "text=/Download/i",
        "button:has-text('Excel')",
        "[role='menuitem']:has-text('Excel')",
        "text=/Excel/i",
    ]

    def __init__(self, script_dir, *, import_adapter=None, defer_import=False):
        super().__init__(script_dir)
        self.import_adapter = import_adapter
        self.defer_import = bool(defer_import)
        self.profile_dir = os.path.join(chrome_profile_dir(self.script_dir), "ramp_manual")
        # Reuse the normal Lark browser profile so the Ramp-link sheet can use
        # the same logged-in Feishu/Lark session instead of asking again.
        self.lark_link_profile_dir = os.path.join(
            chrome_profile_dir(self.script_dir), "lark"
        )
        self.downloaded_zip_path = ""
        self.extracted_csv_path = ""
        self.link_export_paths = []
        self.ramp_context = None
        self.ramp_page = None
        self.lark_link_context = None
        self.lark_link_page = None
        self.manual_download_link_sent = threading.Event()
        self.lark_link_profile_lock_acquired = False
        self.unavailable_ramp_links = set()

    def notify_lark_login_required(self, message):
        self.require_action_signal.emit(message)

    def launch_ramp_browser_context(self, playwright, user_data_dir=None, viewport=None):
        profile_dir = user_data_dir or self.profile_dir
        os.makedirs(profile_dir, exist_ok=True)
        options = {
            "user_data_dir": profile_dir,
            "headless": False,
            "accept_downloads": True,
            "viewport": viewport or {"width": 1366, "height": 900},
            "locale": "en-US",
            "timezone_id": "America/Los_Angeles",
            "args": [
                "--new-window",
                "--no-default-browser-check",
                "--no-first-run",
            ],
        }
        try:
            self.emit_progress("正在启动 Ramp 专用 Chrome 窗口...")
            return launch_persistent(playwright, channel="chrome", **options)
        except Exception as e:
            raise RuntimeError(
                f"启动系统 Chrome 失败。请确认已安装 Google Chrome，或关闭残留的 Ramp 专用 Chrome 窗口后重试: {e}"
            ) from e

    def get_ramp_browser_page(self, playwright, viewport=None):
        if self.ramp_context:
            try:
                if self.ramp_page and not self.ramp_page.is_closed():
                    return self.ramp_context, self.ramp_page
                self.ramp_page = (
                    self.ramp_context.pages[0]
                    if self.ramp_context.pages
                    else self.ramp_context.new_page()
                )
                return self.ramp_context, self.ramp_page
            except Exception:
                self.ramp_context = None
                self.ramp_page = None
        self.ramp_context = self.launch_ramp_browser_context(playwright, viewport=viewport)
        self.configure_ramp_browser_context(self.ramp_context)
        self.ramp_page = (
            self.ramp_context.pages[0] if self.ramp_context.pages else self.ramp_context.new_page()
        )
        return self.ramp_context, self.ramp_page

    def run(self):
        try:
            os.makedirs(self.profile_dir, exist_ok=True)
            os.makedirs(self.lark_link_profile_dir, exist_ok=True)
            os.makedirs(self.download_dir, exist_ok=True)
            os.makedirs(self.backup_dir, exist_ok=True)

            with sync_playwright() as p:
                try:
                    self.emit_stage_progress("triggering_ramp_export", 5)
                    trigger_time = self.trigger_ramp_export(p)
                    while True:
                        self._check_cancelled()
                        self.emit_stage_progress("waiting_for_mail_link", 35)
                        download_link = self.poll_ramp_download_link(p, trigger_time)
                        self.emit_stage_progress("downloading_ramp_file", 58)
                        try:
                            self.downloaded_zip_path = self.download_ramp_file(p, download_link)
                            break
                        except urllib.error.HTTPError as e:
                            if e.code != 404:
                                raise
                            self.unavailable_ramp_links.add(download_link)
                            self.emit_progress(
                                "Ramp 链接表最新链接已失效（404），继续等待新的下载链接出现..."
                            )
                finally:
                    # Persistent browsers must flush and exit while their driver
                    # can still process close requests, including cancellation.
                    self.close_lark_link_context()
                    self.close_ramp_context()

            artifact_path = self.downloaded_zip_path
            if self.defer_import:
                self.emit_stage_progress("preparing_cloud_preview", 70)
            else:
                self.emit_stage_progress("parsing_ramp_file", 70)
                self.extracted_csv_path = self.normalize_ramp_export_to_csv(
                    self.downloaded_zip_path
                )
                artifact_path = self.extracted_csv_path
            target_path = "business_api:source_transactions"
            if not self.defer_import:
                self.emit_stage_progress("writing_ramp_data", 80)
                report = ingest_source_artifact_for_root(
                    "ramp",
                    artifact_path,
                    self.script_dir,
                    import_adapter=self.import_adapter,
                )
                if not report.ok:
                    raise RuntimeError("; ".join(report.errors))
                self.emit_progress(f"Ramp 已上传云端导入：{report.rows_imported} 行。")
                self.cleanup_success_files()
            self.emit_stage_progress("complete", 100)
            self.succeeded.emit(target_path, artifact_path)
        except SourceRefreshCancelled:
            return
        except Exception as e:
            if self._cancel_event.is_set() or self.isInterruptionRequested():
                return
            message = str(e)
            print(f"Ramp 数据源更新失败: {message}")
            self.failed.emit(message)
        finally:
            self.cleanup_link_exports()
            self.close_lark_link_context()
            self.close_ramp_context()

    def trigger_ramp_export(self, playwright):
        """Use the task-owned persistent browser after any human authentication."""

        _context, page = self.get_ramp_browser_page(playwright)
        page = self.open_ramp_transactions_page(_context, page)
        self.ramp_page = page
        if not self.ensure_ramp_transactions_ready(page, playwright, timeout=None):
            raise RuntimeError("Ramp transactions page did not become ready")
        self.emit_progress("Ramp 交易页面已就绪，正在触发导出。")
        self.click_ramp_export(page)
        self.wait_for_ramp_export_confirmation(page)
        trigger_time = datetime.now(UTC)
        self.emit_progress("已开始等待飞书 Ramp 链接表出现本次下载链接。")
        return trigger_time

    def close_ramp_context(self):
        if self.ramp_context:
            try:
                self.ramp_context.close()
            except Exception:
                pass
        self.ramp_context = None
        self.ramp_page = None

    def confirm_manual_download_link_sent(self):
        self.manual_download_link_sent.set()

    def configure_ramp_browser_context(self, context):
        return

    def ensure_ramp_transactions_ready(self, page, playwright, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        action_prompted = False
        wait_started = time.time()
        last_reload = wait_started
        last_restart = wait_started
        while deadline is None or time.time() < deadline:
            self._check_cancelled()
            if self.is_blank_page(page):
                last_restart = time.time()
                last_reload = last_restart
                wait_started = last_restart
                self.restart_ramp_page(page, "检测到 Ramp 浏览器为空白页，正在立即重新打开页面...")
                self._wait(2)
                continue
            if self.wait_for_ramp_transactions_ready(page, timeout=3):
                return True

            url = page.url.lower()
            if any(marker in url for marker in ["/sign-in", "/login", "auth", "sso"]):
                wait_started = time.time()
                last_reload = wait_started
                last_restart = wait_started
                if not action_prompted:
                    action_prompted = True
                    self.require_action_signal.emit(
                        "检测到 Ramp 登录页。请在弹出的浏览器中手动完成登录、SSO 或 MFA，程序会自动继续。"
                    )
                self._wait(2)
                continue
            elif "app.ramp.com" in url and not action_prompted:
                self.emit_progress("Ramp 页面仍在加载，等待登录表单或交易列表出现...")

            if self.detect_ramp_manual_challenge(page) and not action_prompted:
                wait_started = time.time()
                last_reload = wait_started
                last_restart = wait_started
                action_prompted = True
                self.require_action_signal.emit(
                    "Ramp 需要 MFA、验证码、SSO 或设备验证。请在弹出的浏览器中手动完成验证，程序会自动继续。"
                )
                self._wait(2)
                continue

            if (
                time.time() - wait_started >= RAMP_PAGE_RESTART_SECONDS
                and time.time() - last_restart >= RAMP_PAGE_RESTART_SECONDS
            ):
                last_restart = time.time()
                last_reload = last_restart
                wait_started = last_restart
                self.restart_ramp_page(
                    page, "Ramp 页面超过 2 分钟没有进入可操作状态，正在重新打开页面..."
                )
            elif time.time() - last_reload >= RAMP_PAGE_REFRESH_SECONDS:
                last_reload = time.time()
                self.reload_ramp_page(
                    page, "Ramp 页面超过 1 分钟没有进入可操作状态，正在刷新页面..."
                )

            self._wait(2)
        return False

    def is_blank_page(self, page):
        try:
            url = clean_text(page.url).lower()
            if not url or url == "about:blank":
                return True
            if url.startswith("data:") or url.startswith("chrome-error://"):
                return True
            body_text = clean_text(page.locator("body").inner_text(timeout=1000))
            title = clean_text(page.title())
            return not body_text and not title
        except Exception:
            return False

    def open_ramp_transactions_page(self, context, page=None, attempts=4):
        current_page = page or (context.pages[0] if context.pages else context.new_page())
        last_error = None
        for attempt in range(1, attempts + 1):
            try:
                self.emit_progress(f"正在打开 Ramp 页面（第 {attempt} 次）...")
                try:
                    current_page.goto(RAMP_TRANSACTIONS_URL, wait_until="commit", timeout=15000)
                except Exception:
                    current_page.goto(
                        RAMP_TRANSACTIONS_URL, wait_until="domcontentloaded", timeout=15000
                    )
                time.sleep(2)
                if not self.is_blank_page(current_page):
                    return current_page
                self.emit_progress("Ramp 页面仍是空白页，立即重新打开...")
            except Exception as e:
                last_error = e
                self.emit_progress(f"Ramp 页面打开失败，准备重试: {e}")
            try:
                current_page.close()
            except Exception:
                pass
            current_page = context.new_page()
        raise RuntimeError(f"Ramp 页面连续打开失败或停留空白页。最后错误: {last_error}")

    def reload_ramp_page(self, page, message):
        self.emit_progress(message)
        try:
            page.reload(wait_until="domcontentloaded", timeout=15000)
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
            if self.is_blank_page(page):
                page.goto(RAMP_TRANSACTIONS_URL, wait_until="commit", timeout=15000)
        except Exception as e:
            self.emit_progress(f"Ramp 页面刷新失败，准备继续等待: {e}")

    def restart_ramp_page(self, page, message):
        self.emit_progress(message)
        try:
            page.goto(RAMP_TRANSACTIONS_URL, wait_until="commit", timeout=15000)
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
        except Exception as e:
            self.emit_progress(f"Ramp 页面重新打开失败，准备继续等待: {e}")

    def detect_ramp_manual_challenge(self, page):
        selectors = [
            "text=/verification/i",
            "text=/verify/i",
            "text=/multi-factor/i",
            "text=/two-factor/i",
            "text=/captcha/i",
            "text=/code/i",
            "input[autocomplete='one-time-code']",
        ]
        for selector in selectors:
            try:
                if page.locator(selector).first.is_visible(timeout=300):
                    return True
            except Exception:
                continue
        return False

    def clear_system_clipboard(self):
        try:
            import tkinter as tk

            root = tk.Tk()
            root.withdraw()
            root.clipboard_clear()
            root.update()
            root.destroy()
        except Exception:
            pass

    def set_system_clipboard(self, text):
        try:
            import tkinter as tk

            root = tk.Tk()
            root.withdraw()
            root.clipboard_clear()
            root.clipboard_append(clean_text(text))
            root.update()
            root.destroy()
            return True
        except Exception as e:
            self.emit_progress(f"写入系统剪贴板失败: {e}")
            return False

    def read_system_clipboard(self):
        try:
            import tkinter as tk

            root = tk.Tk()
            root.withdraw()
            text = clean_text(root.clipboard_get())
            root.destroy()
            return text
        except Exception:
            return ""

    def fill_ramp_verification_code(self, page, code):
        code = re.sub(r"\D", "", clean_text(code))
        if not code:
            return False
        selectors = [
            "input[autocomplete='one-time-code']",
            "input[inputmode='numeric']",
            "input[type='tel']",
            "input[placeholder*='verification code']",
            "input[placeholder*='Verification code']",
            "input[placeholder*='code']",
            "input[placeholder*='Code']",
            "input[aria-label*='verification code']",
            "input[aria-label*='Verification code']",
            "input[aria-label*='code']",
            "input[aria-label*='Code']",
            "input[name*='code']",
            "input[id*='code']",
            "input[type='text']",
        ]
        deadline = time.time() + 8
        while time.time() < deadline:
            for selector in selectors:
                try:
                    locator = page.locator(selector).first
                    if not locator.is_visible(timeout=500):
                        continue
                    locator.click(timeout=2000)
                    if self.type_ramp_code_like_user(page, locator, code):
                        return True
                except Exception:
                    continue
            time.sleep(0.2)
        return False

    def type_ramp_code_like_user(self, page, locator, code):
        try:
            page.bring_to_front()
            locator.scroll_into_view_if_needed(timeout=3000)
            if self.paste_ramp_code_with_native_clipboard(page, locator, code):
                time.sleep(0.4)
                return self.ramp_verification_code_entered(locator, code)
        except Exception:
            pass
        return False

    def paste_ramp_code_with_native_clipboard(self, page, locator, code):
        if not sys.platform.startswith("win"):
            return False
        if not self.set_system_clipboard(code):
            return False
        if not self.click_locator_with_windows_mouse(page, locator):
            return False
        time.sleep(0.2)
        return self.press_windows_ctrl_v()

    def click_locator_with_windows_mouse(self, page, locator):
        if not sys.platform.startswith("win"):
            return False
        try:
            import ctypes

            box = locator.bounding_box(timeout=1000)
            if not box:
                return False
            screen_point = page.evaluate(
                """
({ x, y }) => {
    const borderX = Math.max(0, (window.outerWidth - window.innerWidth) / 2);
    const toolbarY = Math.max(0, window.outerHeight - window.innerHeight - borderX);
    return {
        x: Math.round(window.screenX + borderX + x),
        y: Math.round(window.screenY + toolbarY + y)
    };
}
""",
                {"x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2},
            )
            x = int(screen_point["x"])
            y = int(screen_point["y"])
            ctypes.windll.user32.SetCursorPos(x, y)
            time.sleep(0.08)
            ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)
            time.sleep(0.04)
            ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)
            return True
        except Exception as e:
            self.emit_progress(f"Windows 原生鼠标点击验证码框失败: {e}")
            return False

    def press_windows_ctrl_v(self):
        return self.press_windows_key_sequence(
            [
                ("down", 0x11),
                ("tap", 0x56),
                ("up", 0x11),
            ]
        )

    def press_windows_key_sequence(self, sequence):
        if not sys.platform.startswith("win"):
            return False
        try:
            import ctypes
            from ctypes import wintypes

            INPUT_KEYBOARD = 1
            KEYEVENTF_KEYUP = 0x0002

            class KEYBDINPUT(ctypes.Structure):
                _fields_ = [
                    ("wVk", wintypes.WORD),
                    ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t),
                ]

            class INPUT_UNION(ctypes.Union):
                _fields_ = [("ki", KEYBDINPUT)]

            class INPUT(ctypes.Structure):
                _fields_ = [("type", wintypes.DWORD), ("union", INPUT_UNION)]

            send_input = ctypes.windll.user32.SendInput

            def send_key(vk, key_up=False):
                flags = KEYEVENTF_KEYUP if key_up else 0
                inp = INPUT(
                    type=INPUT_KEYBOARD, union=INPUT_UNION(ki=KEYBDINPUT(vk, 0, flags, 0, 0))
                )
                if send_input(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
                    raise RuntimeError("SendInput failed")

            for action, vk in sequence:
                if action == "down":
                    send_key(vk)
                elif action == "up":
                    send_key(vk, key_up=True)
                elif action == "tap":
                    send_key(vk)
                    send_key(vk, key_up=True)
                time.sleep(0.04)
            return True
        except Exception as e:
            self.emit_progress(f"Windows 原生按键失败: {e}")
            return False

    def type_with_windows_sendinput(self, text):
        if not sys.platform.startswith("win"):
            return False
        try:
            import ctypes
            from ctypes import wintypes

            INPUT_KEYBOARD = 1
            KEYEVENTF_KEYUP = 0x0002
            VK_CONTROL = 0x11
            VK_A = 0x41
            VK_BACK = 0x08

            class KEYBDINPUT(ctypes.Structure):
                _fields_ = [
                    ("wVk", wintypes.WORD),
                    ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t),
                ]

            class INPUT_UNION(ctypes.Union):
                _fields_ = [("ki", KEYBDINPUT)]

            class INPUT(ctypes.Structure):
                _fields_ = [("type", wintypes.DWORD), ("union", INPUT_UNION)]

            send_input = ctypes.windll.user32.SendInput

            def send_key(vk, key_up=False):
                flags = KEYEVENTF_KEYUP if key_up else 0
                inp = INPUT(
                    type=INPUT_KEYBOARD, union=INPUT_UNION(ki=KEYBDINPUT(vk, 0, flags, 0, 0))
                )
                if send_input(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
                    raise RuntimeError("SendInput failed")

            send_key(VK_CONTROL)
            send_key(VK_A)
            send_key(VK_A, key_up=True)
            send_key(VK_CONTROL, key_up=True)
            time.sleep(0.08)
            send_key(VK_BACK)
            send_key(VK_BACK, key_up=True)
            time.sleep(0.12)
            for index, char in enumerate(clean_text(text)):
                if not char.isdigit():
                    continue
                vk = ord(char)
                send_key(vk)
                send_key(vk, key_up=True)
                time.sleep(0.13 + (index % 3) * 0.04)
            return True
        except Exception as e:
            self.emit_progress(f"Windows 系统级输入验证码失败: {e}")
            return False

    def ramp_verification_code_entered(self, locator, code):
        try:
            value = clean_text(locator.input_value(timeout=1000))
            digits = re.sub(r"\D", "", value)
            return digits == code
        except Exception:
            return False

    def paste_ramp_code_via_dom(self, locator, code):
        script = """
(input, code) => {
    const text = String(code || '').replace(/\\D/g, '');
    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    input.focus();
    input.select();
    try {
        const pasteEvent = new ClipboardEvent('paste', {
            bubbles: true,
            cancelable: true,
            clipboardData: new DataTransfer()
        });
        pasteEvent.clipboardData.setData('text/plain', text);
        input.dispatchEvent(pasteEvent);
    } catch (e) {
        // Some Chromium builds reject synthetic ClipboardEvent data; setter below is the fallback.
    }
    nativeSetter.call(input, text);
    input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertFromPaste', data: text }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    input.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true }));
    return String(input.value || '').replace(/\\D/g, '') === text;
}
"""
        try:
            return bool(locator.evaluate(script, code))
        except Exception:
            return False

    def trust_ramp_device(self, page):
        if self.is_ramp_device_trusted(page):
            return True
        if self.click_trust_device_row_by_text(page):
            return True
        try:
            label = page.get_by_text(
                re.compile(r"Trust this device|Remember this device", re.I)
            ).first
            if label.is_visible(timeout=800):
                container = label.locator(
                    "xpath=ancestor::*[self::label or self::div or self::section or self::button][1]"
                )
                checkbox = container.locator("input[type='checkbox']").first
                if checkbox.is_visible(timeout=800):
                    if not checkbox.is_checked(timeout=1000):
                        checkbox.check(timeout=3000)
                    if checkbox.is_checked(timeout=1000):
                        return True
                for click_target in [container, label]:
                    try:
                        click_target.scroll_into_view_if_needed(timeout=3000)
                        click_target.click(timeout=3000)
                        time.sleep(0.2)
                        if self.is_ramp_device_trusted(page):
                            return True
                    except Exception:
                        continue
                try:
                    box = label.bounding_box(timeout=1000)
                    if box:
                        for x_offset in [-28, -18, -8, 8]:
                            page.mouse.click(
                                max(0, box["x"] + x_offset), box["y"] + box["height"] / 2
                            )
                            time.sleep(0.2)
                            if self.is_ramp_device_trusted(page):
                                return True
                except Exception:
                    pass
        except Exception:
            pass
        selectors = [
            "input[type='checkbox'][name*='trust']",
            "input[type='checkbox'][id*='trust']",
            "[role='checkbox']:has-text('Trust')",
            "[aria-label*='Trust'][role='checkbox']",
            "input[type='checkbox']",
        ]
        for selector in selectors:
            try:
                checkbox = page.locator(selector).first
                if checkbox.is_visible(timeout=800):
                    if selector.startswith("input"):
                        if not checkbox.is_checked(timeout=1000):
                            checkbox.check(timeout=3000)
                        if checkbox.is_checked(timeout=1000):
                            return True
                    else:
                        checkbox.click(timeout=3000)
                    if self.is_ramp_device_trusted(page):
                        return True
            except Exception:
                continue
        if self.trust_ramp_device_via_dom(page):
            return True
        return self.trust_ramp_device_by_coordinates(page)

    def click_trust_device_row_by_text(self, page):
        try:
            trust_text = page.get_by_text(
                re.compile(r"^\s*(Trust this device|Remember this device)\??\s*$", re.I)
            ).first
            if not trust_text.is_visible(timeout=800):
                return False
            trust_text.scroll_into_view_if_needed(timeout=3000)
            box = trust_text.bounding_box(timeout=1000)
            if not box:
                return False
            click_points = [
                (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2),
                (box["x"] + 16, box["y"] + box["height"] / 2),
                (box["x"] - 24, box["y"] + box["height"] / 2),
                (box["x"] - 34, box["y"] + box["height"] / 2),
                (box["x"] + 8, box["y"] + box["height"] / 2),
            ]
            clicked = False
            for x, y in click_points:
                page.mouse.click(max(0, x), max(0, y))
                clicked = True
                time.sleep(0.25)
                if self.is_ramp_device_trusted(page):
                    return True
            if clicked:
                self.emit_progress("已点击 Ramp Trust this device 所在行。")
            return clicked
        except Exception:
            return False

    def is_ramp_device_trusted(self, page):
        try:
            return bool(
                page.evaluate("""
() => {
    const visible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
    };
    const normalize = (text) => String(text || '').trim().toLowerCase();
    const trustWords = (text) => text.includes('trust this device') || text.includes('remember this device') || text.includes('trust');
    for (const input of Array.from(document.querySelectorAll('input[type="checkbox"]'))) {
        const id = input.id || '';
        const label = id ? document.querySelector(`label[for="${CSS.escape(id)}"]`) : null;
        const wrapper = input.closest('label, div, section, form, [role="checkbox"]');
        const text = normalize([input.name, input.id, input.getAttribute('aria-label'), label && label.innerText, wrapper && wrapper.innerText].filter(Boolean).join(' '));
        if (trustWords(text)) return input.checked || input.getAttribute('aria-checked') === 'true';
    }
    for (const checkbox of Array.from(document.querySelectorAll('[role="checkbox"]')).filter(visible)) {
        const wrapper = checkbox.closest('label, div, section, form') || checkbox;
        const text = normalize([checkbox.getAttribute('aria-label'), checkbox.innerText, wrapper && wrapper.innerText].filter(Boolean).join(' '));
        if (trustWords(text)) {
            return checkbox.getAttribute('aria-checked') === 'true' || checkbox.className.toString().toLowerCase().includes('checked');
        }
    }
    return false;
}
""")
            )
        except Exception:
            return False

    def fill_first_visible(self, page, selectors, value, timeout=5000, fallback_kind=None):
        deadline = time.time() + timeout / 1000
        while time.time() < deadline:
            for selector in selectors:
                try:
                    locator = page.locator(selector).first
                    if locator.is_visible(timeout=500):
                        locator.click(timeout=2000)
                        locator.fill(value, timeout=3000)
                        return True
                except Exception:
                    continue
            if fallback_kind and self.fill_ramp_input_via_dom(page, fallback_kind, value):
                return True
            time.sleep(0.2)
        return False

    def click_optional(self, page, selectors, timeout=5000):
        try:
            self.click_first_visible(page, selectors, timeout=timeout, description="登录按钮")
            return True
        except Exception:
            return False

    def click_ramp_login_button(self, page, labels):
        for label in labels:
            try:
                button = page.get_by_role(
                    "button", name=re.compile(rf"^{re.escape(label)}$", re.I)
                ).first
                if button.is_visible(timeout=1000):
                    button.click(timeout=5000)
                    return True
            except Exception:
                continue
        selectors = [f"button:has-text('{label}')" for label in labels] + ["button[type='submit']"]
        if self.click_optional(page, selectors, timeout=5000):
            return True
        return self.click_ramp_button_via_dom(page, labels)

    def click_ramp_password_sign_in_link(self, page):
        selectors = [
            "text=/Use your password to sign in/i",
            "a:has-text('Use your password to sign in')",
            "button:has-text('Use your password to sign in')",
            "[role='button']:has-text('Use your password to sign in')",
            "text=/password to sign in/i",
            "text=/use your password/i",
        ]
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                if locator.is_visible(timeout=800):
                    locator.scroll_into_view_if_needed(timeout=3000)
                    locator.click(timeout=5000)
                    return True
            except Exception:
                continue
        return self.click_ramp_password_link_via_dom(page)

    def fill_ramp_input_via_dom(self, page, kind, value):
        script = """
({ kind, value }) => {
    const visible = (el) => {
        if (!el || el.disabled || el.readOnly) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
    };
    const normalize = (text) => String(text || '').toLowerCase();
    const scoreInput = (input) => {
        const text = [
            input.type,
            input.name,
            input.id,
            input.placeholder,
            input.getAttribute('aria-label'),
            input.getAttribute('autocomplete')
        ].map(normalize).join(' ');
        if (kind === 'password') {
            if (input.type === 'password') return 100;
            return text.includes('password') ? 80 : 0;
        }
        if (kind === 'otp') {
            if (text.includes('one-time-code')) return 120;
            if (text.includes('verification') && text.includes('code')) return 110;
            if (text.includes('code')) return 90;
            if (input.type === 'tel' || input.inputMode === 'numeric') return 80;
            if (input.type === 'text' || input.type === '') return 20;
            return 0;
        }
        if (input.type === 'email') return 100;
        if (text.includes('email')) return 90;
        if (input.type === 'text' || input.type === '') return 10;
        return 0;
    };
    const inputs = Array.from(document.querySelectorAll('input'))
        .filter(visible)
        .map((input) => ({ input, score: scoreInput(input) }))
        .filter((item) => item.score > 0)
        .sort((a, b) => b.score - a.score);
    if (!inputs.length) return false;
    const input = inputs[0].input;
    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    input.focus();
    input.select();
    nativeSetter.call(input, '');
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    nativeSetter.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    input.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true }));
    return String(input.value || '').replace(/\\D/g, '') === String(value || '').replace(/\\D/g, '');
}
"""
        try:
            return bool(page.evaluate(script, {"kind": kind, "value": value}))
        except Exception:
            return False

    def click_ramp_button_via_dom(self, page, labels):
        script = """
(labels) => {
    const wanted = labels.map((label) => String(label).toLowerCase());
    const visible = (el) => {
        if (!el || el.disabled) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
    };
    const candidates = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]'))
        .filter(visible);
    for (const el of candidates) {
        const text = String(el.innerText || el.value || el.getAttribute('aria-label') || '').trim().toLowerCase();
        if (wanted.some((label) => text === label.toLowerCase() || text.includes(label.toLowerCase()))) {
            el.scrollIntoView({ block: 'center', inline: 'center' });
            el.click();
            return true;
        }
    }
    if (candidates.length === 1) {
        candidates[0].click();
        return true;
    }
    return false;
}
"""
        try:
            return bool(page.evaluate(script, labels))
        except Exception:
            return False

    def trust_ramp_device_via_dom(self, page):
        script = """
() => {
    const visible = (el) => {
        if (!el || el.disabled) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
    };
    const normalize = (text) => String(text || '').trim().toLowerCase();
    const trustWords = (text) => text.includes('trust this device') || text.includes('remember this device') || text.includes('trust');
    const clickElement = (el) => {
        if (!el) return false;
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
    for (const input of Array.from(document.querySelectorAll('input[type="checkbox"]'))) {
        const id = input.id || '';
        const label = id ? document.querySelector(`label[for="${CSS.escape(id)}"]`) : null;
        const wrapper = input.closest('label, div, section, form');
        const text = normalize([
            input.id,
            input.name,
            input.getAttribute('aria-label'),
            label && label.innerText,
            wrapper && wrapper.innerText
        ].filter(Boolean).join(' '));
        if (trustWords(text)) {
            if (!input.checked) {
                clickElement(label || wrapper || input);
                if (!input.checked) clickElement(input);
                input.dispatchEvent(new Event('change', { bubbles: true }));
            }
            return input.checked;
        }
    }
    for (const checkbox of Array.from(document.querySelectorAll('[role="checkbox"]')).filter(visible)) {
        const wrapper = checkbox.closest('label, div, section, form') || checkbox;
        const text = normalize([checkbox.getAttribute('aria-label'), checkbox.innerText, wrapper && wrapper.innerText].filter(Boolean).join(' '));
        if (trustWords(text)) {
            if (checkbox.getAttribute('aria-checked') !== 'true') {
                clickElement(checkbox);
                checkbox.dispatchEvent(new Event('change', { bubbles: true }));
            }
            return checkbox.getAttribute('aria-checked') === 'true' || checkbox.className.toString().toLowerCase().includes('checked');
        }
    }
    return false;
}
"""
        try:
            return bool(page.evaluate(script))
        except Exception:
            return False

    def trust_ramp_device_by_coordinates(self, page):
        try:
            box = page.get_by_text(
                re.compile(r"Trust this device|Remember this device", re.I)
            ).first.bounding_box(timeout=1000)
            if not box:
                return False
            page.mouse.click(max(0, box["x"] - 22), box["y"] + box["height"] / 2)
            time.sleep(0.2)
            return self.is_ramp_device_trusted(page)
        except Exception:
            return False

    def click_ramp_password_link_via_dom(self, page):
        script = """
() => {
    const visible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
    };
    const candidates = Array.from(document.querySelectorAll('a, button, [role="button"], span, div'))
        .filter(visible);
    for (const el of candidates) {
        const text = String(el.innerText || el.textContent || el.getAttribute('aria-label') || '').trim().toLowerCase();
        if (text.includes('use your password') || text.includes('password to sign in')) {
            el.scrollIntoView({ block: 'center', inline: 'center' });
            el.click();
            return true;
        }
    }
    return false;
}
"""
        try:
            return bool(page.evaluate(script))
        except Exception:
            return False

    def wait_for_ramp_transactions_ready(self, page, timeout=180):
        deadline = time.time() + timeout
        ready_selectors = [
            "h1:has-text('Card transactions')",
            "h1:has-text('Transactions')",
            "text=/Card transactions/i",
            "text=/Transactions/i",
            "button:has-text('Export')",
            "[role='button']:has-text('Export')",
            "[aria-label*='Export']",
            "[data-testid*='export']",
        ]
        while time.time() < deadline:
            try:
                page.wait_for_load_state("domcontentloaded", timeout=3000)
            except Exception:
                pass
            for selector in ready_selectors:
                try:
                    if page.locator(selector).first.is_visible(timeout=800):
                        return True
                except Exception:
                    continue
            time.sleep(1)
        return False

    def click_ramp_export(self, page):
        deadline = time.time() + 90
        last_error = None
        while time.time() < deadline:
            try:
                button = page.get_by_role("button", name=re.compile(r"Export", re.I)).first
                button.wait_for(state="visible", timeout=5000)
                button.scroll_into_view_if_needed(timeout=3000)
                button.click(timeout=5000)
                break
            except Exception as e:
                last_error = e
            try:
                self.click_first_visible(
                    page,
                    self.RAMP_EXPORT_BUTTON_SELECTORS,
                    timeout=5000,
                    description="Ramp Export 按钮",
                )
                break
            except Exception as e:
                last_error = e
            try:
                if self.click_ramp_export_icon_button(page):
                    break
            except Exception as e:
                last_error = e
            try:
                if self.click_ramp_export_button_left_of_options(page):
                    break
            except Exception as e:
                last_error = e
            try:
                if self.click_ramp_export_icon_by_hover(page):
                    break
            except Exception as e:
                last_error = e
            try:
                self.capture_debug(page, "ramp_export_button_waiting")
            except Exception:
                pass
            try:
                self.emit_progress(f"当前 Ramp 页面: {page.title()} | {page.url}")
            except Exception:
                pass
            try:
                visible_buttons = self.describe_visible_ramp_buttons(page)
                if visible_buttons:
                    self.emit_progress(f"Ramp 可见按钮: {visible_buttons}")
            except Exception:
                pass
            try:
                self.reload_ramp_page(page, "Ramp Export 图标尚未出现，刷新交易页面后继续等待...")
            except Exception:
                pass
            try:
                self.click_first_visible(
                    page,
                    self.RAMP_EXPORT_BUTTON_SELECTORS,
                    timeout=5000,
                    description="Ramp Export 按钮",
                )
                break
            except Exception as e:
                last_error = e
                self.emit_progress("Ramp Export 按钮尚未出现，继续等待页面加载...")
                time.sleep(3)
        else:
            self.capture_debug(page, "ramp_export_button_missing")
            raise RuntimeError(
                f"点击 Ramp Export 按钮失败，页面可能尚未加载完成或账号无导出权限。最后错误: {last_error}"
            )

        time.sleep(1)
        for selector in self.RAMP_EXPORT_OPTION_SELECTORS:
            try:
                option = page.locator(selector).first
                if option.is_visible(timeout=1200):
                    option.click(timeout=5000)
                    self.emit_progress("已选择 Ramp 导出格式。")
                    return
            except Exception:
                continue
        self.emit_progress("未发现格式下拉选项，可能点击 Export 后已直接发送邮件。")

    def click_ramp_export_icon_button(self, page):
        selectors = [
            "button[aria-label*='Export' i]",
            "[role='button'][aria-label*='Export' i]",
            "button[title*='Export' i]",
            "[role='button'][title*='Export' i]",
            "[data-testid*='export' i]",
            "[data-test*='export' i]",
        ]
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                if locator.is_visible(timeout=800):
                    locator.scroll_into_view_if_needed(timeout=3000)
                    locator.click(timeout=5000)
                    self.emit_progress("已点击 Ramp Export 图标按钮。")
                    return True
            except Exception:
                continue
        return False

    def click_ramp_export_button_left_of_options(self, page):
        options_button = None
        for selector in [
            "button:has-text('Options')",
            "[role='button']:has-text('Options')",
            "button[aria-label*='Options' i]",
            "[role='button'][aria-label*='Options' i]",
        ]:
            try:
                candidate = page.locator(selector).first
                if candidate.is_visible(timeout=800):
                    options_button = candidate
                    break
            except Exception:
                continue
        if not options_button:
            return False

        options_box = options_button.bounding_box(timeout=1000)
        if not options_box:
            return False
        options_center_y = options_box["y"] + options_box["height"] / 2

        candidates = page.locator("button, [role='button']")
        best_index = None
        best_distance = None
        count = min(candidates.count(), 80)
        for index in range(count):
            try:
                candidate = candidates.nth(index)
                if not candidate.is_visible(timeout=200):
                    continue
                box = candidate.bounding_box(timeout=500)
                if not box:
                    continue
                center_x = box["x"] + box["width"] / 2
                center_y = box["y"] + box["height"] / 2
                if center_x >= options_box["x"]:
                    continue
                if abs(center_y - options_center_y) > max(options_box["height"], box["height"], 32):
                    continue
                distance = options_box["x"] - (box["x"] + box["width"])
                if distance < -5 or distance > 180:
                    continue
                label = clean_text(
                    candidate.get_attribute("aria-label")
                    or candidate.get_attribute("title")
                    or candidate.inner_text(timeout=300)
                )
                if re.search(r"option|filter|search|refresh", label, re.I):
                    continue
                if best_distance is None or distance < best_distance:
                    best_index = index
                    best_distance = distance
            except Exception:
                continue

        if best_index is None:
            return False
        button = candidates.nth(best_index)
        button.scroll_into_view_if_needed(timeout=3000)
        try:
            button.hover(timeout=2000)
            time.sleep(0.4)
        except Exception:
            pass
        button.click(timeout=5000)
        self.emit_progress("已点击 Options 左侧的 Ramp 下载/Export 图标。")
        return True

    def click_ramp_export_icon_by_hover(self, page):
        candidates = page.locator("button, [role='button']")
        count = min(candidates.count(), 80)
        for index in range(count):
            try:
                candidate = candidates.nth(index)
                if not candidate.is_visible(timeout=200):
                    continue
                box = candidate.bounding_box(timeout=500)
                if not box or box["y"] > 240:
                    continue
                label = clean_text(
                    candidate.get_attribute("aria-label")
                    or candidate.get_attribute("title")
                    or candidate.inner_text(timeout=300)
                )
                if re.search(r"export|download", label, re.I):
                    candidate.click(timeout=5000)
                    self.emit_progress("已点击 Ramp Export/Download 图标按钮。")
                    return True
                candidate.hover(timeout=1500)
                time.sleep(0.35)
                tooltip = (
                    page.get_by_role("tooltip")
                    .filter(has_text=re.compile(r"Export|Download", re.I))
                    .first
                )
                if tooltip.is_visible(timeout=300):
                    candidate.click(timeout=5000)
                    self.emit_progress("已通过悬停提示识别并点击 Ramp Export 图标。")
                    return True
            except Exception:
                continue
        return False

    def describe_visible_ramp_buttons(self, page):
        script = """
() => Array.from(document.querySelectorAll('button,[role="button"]'))
    .filter((el) => {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
    })
    .slice(0, 30)
    .map((el) => {
        const rect = el.getBoundingClientRect();
        return [
            (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 30),
            el.getAttribute('aria-label') || '',
            el.getAttribute('title') || '',
            Math.round(rect.x) + ',' + Math.round(rect.y) + ',' + Math.round(rect.width) + 'x' + Math.round(rect.height)
        ].filter(Boolean).join(' | ');
    })
    .filter(Boolean)
    .join(' ; ')
"""
        return clean_text(page.evaluate(script))[:900]

    def wait_for_ramp_export_confirmation(self, page):
        confirmation_selectors = [
            "text=/email/i",
            "text=/sent/i",
            "text=/success/i",
            "text=/export/i",
        ]
        for selector in confirmation_selectors:
            try:
                page.locator(selector).first.wait_for(state="visible", timeout=8000)
                return True
            except Exception:
                continue
        time.sleep(5)
        return False

    def poll_ramp_download_link(self, playwright, trigger_time):
        deadline = (
            None
            if RAMP_LINK_POLL_TIMEOUT_SECONDS is None
            else time.time() + RAMP_LINK_POLL_TIMEOUT_SECONDS
        )
        last_error = None
        last_export_fallback_at = 0.0
        while deadline is None or time.time() < deadline:
            self._check_cancelled()
            try:
                link = self.copy_latest_ramp_download_link(playwright, trigger_time)
                if link:
                    self.emit_progress("已从飞书 Ramp 链接表最上面一行读取到本次导出链接。")
                    return link
                if time.time() - last_export_fallback_at >= max(RAMP_LINK_POLL_SECONDS, 30):
                    last_export_fallback_at = time.time()
                    export_path = self.export_ramp_link_table(playwright)
                    self.link_export_paths.append(export_path)
                    link = self.find_latest_ramp_link(export_path, trigger_time)
                    if link:
                        self.emit_progress("已通过导出 Ramp 链接表读取到本次下载链接。")
                        return link
                self.emit_progress("飞书 Ramp 链接表最上面一行尚未出现本次导出链接，继续等待...")
            except LarkLoginRequiredError as e:
                self.require_action_signal.emit(
                    "飞书 Ramp 链接表需要登录。请在弹出的浏览器中完成登录。"
                )
                last_error = e
            except Exception as e:
                last_error = e
                self.emit_progress(f"读取 Ramp 链接表失败，稍后重试: {e}")
            self._wait(RAMP_LINK_POLL_SECONDS)
        raise RuntimeError(
            f"在 {RAMP_LINK_POLL_TIMEOUT_SECONDS} 秒内未获取到 Ramp 下载链接。最后错误: {last_error}"
        )

    def get_lark_link_page(self, playwright, accept_downloads=False):
        if self.lark_link_context:
            try:
                page = self.lark_link_page
                if page is None or page.is_closed():
                    page = (
                        self.lark_link_context.pages[0]
                        if self.lark_link_context.pages
                        else self.lark_link_context.new_page()
                    )
                    self.lark_link_page = page
                return self.lark_link_context, page
            except Exception:
                self.close_lark_link_context()
        os.makedirs(self.lark_link_profile_dir, exist_ok=True)
        try:
            self.emit_progress("正在等待飞书链接表浏览器 Profile 空闲...")
            self.lark_link_profile_lock_acquired = self._acquire_refresh_lock(LARK_BROWSER_PROFILE_LOCK)
            if not self.lark_link_profile_lock_acquired:
                raise RuntimeError("等待飞书浏览器 Profile 空闲超时，请稍后重试。")
            self.lark_link_context = launch_persistent(
                playwright,
                user_data_dir=self.lark_link_profile_dir,
                headless=True,
                accept_downloads=accept_downloads,
                viewport={"width": 1366, "height": 900},
                locale="zh-CN",
            )
        except Exception as e:
            if self.lark_link_profile_lock_acquired:
                try:
                    LARK_BROWSER_PROFILE_LOCK.release()
                except Exception:
                    pass
                self.lark_link_profile_lock_acquired = False
            raise RuntimeError(
                f"无法打开飞书 Ramp 链接表浏览器。请确认 Lark 自动更新窗口已关闭后重试。 原因: {e}"
            ) from e
        try:
            self.lark_link_context.grant_permissions(
                ["clipboard-read", "clipboard-write"],
                origin="https://z1wxnr4c1l.sg.larksuite.com",
            )
        except Exception:
            pass
        self.lark_link_page = (
            self.lark_link_context.pages[0]
            if self.lark_link_context.pages
            else self.lark_link_context.new_page()
        )
        return self.lark_link_context, self.lark_link_page

    def close_lark_link_context(self):
        if self.lark_link_context:
            try:
                self.lark_link_context.close()
            except Exception:
                pass
        self.lark_link_context = None
        self.lark_link_page = None
        if self.lark_link_profile_lock_acquired:
            try:
                LARK_BROWSER_PROFILE_LOCK.release()
            except Exception:
                pass
            self.lark_link_profile_lock_acquired = False

    def copy_latest_ramp_download_link(self, playwright, trigger_time):
        _context, page = self.get_lark_link_page(playwright, accept_downloads=True)
        page.goto(RAMP_LINK_TABLE_URL, wait_until="domcontentloaded", timeout=45000)
        if self.is_login_page(page):
            self.require_action_signal.emit(
                "请在弹出的浏览器中完成飞书登录，以便复制 Ramp 邮件链接表。"
            )
        if not self.wait_for_lark_export_page_ready(
            page, timeout=180, require_export_controls=False
        ):
            return ""
        # Give the Feishu grid enough time to render rows before reading cells.
        time.sleep(3)
        link_text = self.copy_lark_table_cell_text(
            page, [(300, 160), (320, 160), (340, 160), (360, 160), (300, 168)]
        )
        link = self.extract_first_url(link_text)
        if not link:
            return ""
        date_text = self.copy_lark_table_cell_text(
            page, [(515, 160), (530, 160), (560, 160), (515, 168), (530, 168)]
        )
        sent_at = self.parse_ramp_link_time(date_text)
        if sent_at:
            diff = (sent_at - trigger_time).total_seconds()
            if -60 <= diff <= RAMP_LINK_TOLERANCE_SECONDS:
                if link in self.unavailable_ramp_links:
                    self.emit_progress("已跳过此前确认失效的 Ramp 下载链接。")
                    return ""
                return link
            self.emit_progress("已复制到 Ramp 链接表第一行，但时间不属于本次导出，继续等待...")
            return ""
        self.emit_progress(
            "已复制到 Ramp 链接表第一行链接但未读到时间；不使用未经时间确认的链接，改用导出链接表校验。"
        )
        return ""

    def copy_lark_table_cell_text(self, page, click_points):
        try:
            page.bring_to_front()
        except Exception:
            pass
        for x, y in click_points:
            self.clear_system_clipboard()
            try:
                page.mouse.click(x, y)
                time.sleep(0.15)
                page.keyboard.press("Control+C")
                time.sleep(0.4)
                text = self.read_system_clipboard()
                if not text:
                    text = clean_text(
                        page.evaluate(
                            "() => navigator.clipboard ? navigator.clipboard.readText() : ''"
                        )
                    )
                if text:
                    return text
            except Exception:
                continue
        return ""

    def extract_first_url(self, text):
        match = re.search(r"https?://[^\s\"'<>]+", clean_text(text), re.I)
        return match.group(0) if match else ""

    def export_ramp_link_table(self, playwright):
        _context, page = self.get_lark_link_page(playwright, accept_downloads=True)
        return self.export_lark_excel(
            page,
            interactive_login=True,
            export_url=RAMP_LINK_TABLE_URL,
            expected_url_marker="",
            prefix="ramp_link_export",
            page_label="飞书 Ramp 链接表",
            login_message="请在弹出的浏览器中完成飞书登录，以便读取 Ramp 邮件链接表。",
            timeout_debug_name="ramp_link_table_timeout",
            download_range_table_name=RAMP_LINK_DOWNLOAD_RANGE_TABLE_NAME,
            select_download_range=False,
        )

    def wait_for_lark_export_page_ready(self, page, timeout=300, require_export_controls=True):
        deadline = time.time() + timeout
        grid_ready_selectors = [
            ".bitable-toolbar",
            "[class*='bitable']",
            "[class*='Bitable']",
            "[role='grid']",
            "table",
        ]
        export_ready_selectors = [
            ".more-btn",
            "button:has-text('更多')",
            "button:has-text('More')",
            "text=/导出/",
            "text=/Export/i",
        ]
        stable_seen_at = None
        while time.time() < deadline:
            try:
                page.wait_for_load_state("domcontentloaded", timeout=3000)
            except Exception:
                pass
            if self.is_login_page(page):
                time.sleep(1)
                continue
            grid_ready = False
            for selector in grid_ready_selectors:
                try:
                    if page.locator(selector).first.is_visible(timeout=800):
                        grid_ready = True
                        break
                except Exception:
                    continue
            if not grid_ready:
                stable_seen_at = None
                time.sleep(1)
                continue
            if require_export_controls:
                export_ready = False
                for selector in export_ready_selectors:
                    try:
                        if page.locator(selector).first.is_visible(timeout=800):
                            export_ready = True
                            break
                    except Exception:
                        continue
                if not export_ready:
                    stable_seen_at = None
                    time.sleep(1)
                    continue
            if stable_seen_at is None:
                stable_seen_at = time.time()
                time.sleep(1)
                continue
            if time.time() - stable_seen_at >= 2:
                return True
            time.sleep(1)
        return False

    def configure_ramp_link_download_modal(self, page):
        try:
            self.wait_for_first_visible(
                page,
                ['text="下载设置"', 'text="Download settings"', "div[role='dialog']"],
                timeout=15000,
            )
        except Exception:
            self.capture_debug(page, "ramp_link_download_modal_missing")
            raise RuntimeError("未检测到飞书 Ramp 链接表下载设置弹窗。") from None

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

        try:
            self.click_first_visible(
                page,
                self.DOWNLOAD_RANGE_SELECTORS,
                timeout=2500,
                description="当前数据表的全部数据",
            )
            return
        except Exception:
            pass

        if self.open_generic_download_range_dropdown(page):
            time.sleep(0.5)
            try:
                self.click_first_visible(
                    page,
                    self.DOWNLOAD_RANGE_SELECTORS,
                    timeout=5000,
                    description="当前数据表的全部数据",
                )
                return
            except Exception:
                pass

        self.emit_progress("未能确认 Ramp 链接表下载范围，继续使用弹窗默认范围。")

    def open_generic_download_range_dropdown(self, page):
        selectors = [
            "div[role='dialog'] [role='combobox']",
            "div[role='dialog'] [class*='select']",
            "div[role='dialog'] [class*='dropdown']",
        ]
        for selector in selectors:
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
                    if any(skip in text for skip in ["Excel", "CSV", "下载", "Download"]):
                        continue
                    locator.scroll_into_view_if_needed(timeout=3000)
                    locator.click(timeout=5000)
                    return True
                except Exception:
                    continue
        return False

    def download_link_table_export_file(self, page, prefix="ramp_link_export"):
        self.emit_progress("正在导出飞书表格...")
        try:
            with page.expect_download(timeout=90000) as download_info:
                self.click_first_visible(
                    page, self.DOWNLOAD_BUTTON_SELECTORS, timeout=10000, description="下载按钮"
                )
            download = download_info.value
        except Exception:
            self.capture_debug(page, "ramp_link_download_missing")
            raise RuntimeError("飞书 Ramp 链接表导出未捕获到下载事件。") from None

        suggested_name = self.safe_filename(download.suggested_filename or f"{prefix}.xlsx")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        save_path = os.path.join(self.download_dir, f"{prefix}_{timestamp}_{suggested_name}")
        download.save_as(save_path)
        self.validate_downloaded_workbook(save_path)
        return save_path

    def find_latest_ramp_link(self, export_path, trigger_time):
        df = pd.read_excel(
            export_path,
            sheet_name=RAMP_LINK_EXPORT_SHEET_NAME,
            header=None,
            skiprows=1,
            usecols=[0, 1],
            engine="openpyxl",
        )
        matched_candidates = []
        dated_candidates = []
        for row in df.itertuples(index=False, name=None):
            link = clean_text(row[0] if len(row) > 0 else "")
            if not self.is_download_url(link):
                continue
            if link in self.unavailable_ramp_links:
                continue
            sent_at = self.parse_ramp_link_time(row[1] if len(row) > 1 else "")
            if not sent_at:
                continue
            dated_candidates.append((sent_at, link))
            diff = (sent_at - trigger_time).total_seconds()
            if -60 <= diff <= RAMP_LINK_TOLERANCE_SECONDS:
                matched_candidates.append((sent_at, link))
        selection_reason = ""
        selected = None
        if matched_candidates:
            matched_candidates.sort(key=lambda item: item[0], reverse=True)
            selected = matched_candidates[0]
            selection_reason = "matched_trigger_time"
        elif dated_candidates:
            dated_candidates.sort(key=lambda item: item[0], reverse=True)
            selected = dated_candidates[0]
            selection_reason = "latest_dated_link"

        if selected:
            if selection_reason == "matched_trigger_time":
                self.emit_progress("已在 Ramp 链接表导出文件中找到本次时间匹配的下载链接。")
            else:
                self.emit_progress("未找到本次时间匹配链接，改用 Ramp 链接表中最新日期的下载链接。")
        return selected[1] if selected else ""

    def is_download_url(self, value):
        return bool(re.match(r"^https?://", clean_text(value), re.I))

    def parse_ramp_link_time(self, value):
        text = clean_text(value)
        if not text:
            return None
        if isinstance(value, datetime):
            dt = value
        else:
            match = re.search(
                r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?", text
            )
            if not match:
                return None
            year, month, day, hour, minute = [int(part) for part in match.groups()[:5]]
            second = int(match.group(6) or 0)
            dt = datetime(year, month, day, hour, minute, second)
        offset_match = re.search(r"GMT\s*([+-])\s*(\d{1,2})", text, re.I)
        tz = timezone(timedelta(hours=8))
        if offset_match:
            sign = 1 if offset_match.group(1) == "+" else -1
            tz = timezone(timedelta(hours=sign * int(offset_match.group(2))))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(UTC)

    def download_ramp_file(self, playwright, url):
        self.emit_progress("正在后台下载 Ramp 链接表中的文件，不再打开 Ramp 自动化浏览器...")
        parsed = urllib.parse.urlparse(url)
        guessed_name = os.path.basename(parsed.path) or "ramp_export"
        suggested_name = self.safe_filename(guessed_name)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        save_path = os.path.join(self.download_dir, f"ramp_export_{timestamp}_{suggested_name}")
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/125.0 Safari/537.36"
                )
            },
        )
        with urllib.request.urlopen(req, timeout=180) as response:
            cd_name = self.filename_from_content_disposition(
                response.headers.get("Content-Disposition", "")
            )
            content_type = response.headers.get("Content-Type", "")
            if cd_name:
                save_path = os.path.join(
                    self.download_dir, f"ramp_export_{timestamp}_{self.safe_filename(cd_name)}"
                )
            elif "." not in os.path.basename(save_path):
                save_path = f"{save_path}{self.guess_ramp_export_extension(content_type)}"
            with open(save_path, "wb") as f:
                shutil.copyfileobj(response, f)
        save_path = self.validate_ramp_export_file(save_path)
        self.emit_progress(f"Ramp 文件已保存: {save_path}")
        return save_path

    def download_ramp_zip(self, playwright, url):
        return self.download_ramp_file(playwright, url)

    def filename_from_content_disposition(self, value):
        match = re.search(r"filename\*=UTF-8''([^;]+)", value, re.I)
        if match:
            return urllib.parse.unquote(match.group(1))
        match = re.search(r'filename="?([^";]+)"?', value, re.I)
        return match.group(1) if match else ""

    def guess_ramp_export_extension(self, content_type):
        lowered = (content_type or "").lower()
        if "zip" in lowered:
            return ".zip"
        if "csv" in lowered or "text/plain" in lowered:
            return ".csv"
        if "spreadsheet" in lowered or "excel" in lowered:
            return ".xlsx"
        return ".csv"

    def validate_ramp_export_file(self, path):
        if not os.path.exists(path) or os.path.getsize(path) <= 0:
            raise RuntimeError("Ramp 下载文件为空或不存在。")
        ext = os.path.splitext(path)[1].lower()
        if ext == ".zip":
            self.validate_ramp_zip(path)
            return path
        elif ext == ".csv":
            return path
        elif ext in {".xlsx", ".xlsm"}:
            return self.normalize_downloaded_workbook(path, prefix="ramp_export")
        elif not self.looks_like_csv_file(path):
            raise RuntimeError(f"Ramp 下载文件格式无法识别: {ext}")
        csv_path = os.path.splitext(path)[0] + ".csv"
        os.replace(path, csv_path)
        return csv_path

    def wait_for_ramp_download(self, page, original_url, playwright, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        action_prompted = False
        last_error = None
        download_selectors = [
            "button:has-text('Download')",
            "a:has-text('Download')",
            "[role='button']:has-text('Download')",
            "a[download]",
            "text=/Download/i",
            "text=/下载/",
        ]
        while deadline is None or time.time() < deadline:
            self._check_cancelled()
            url = page.url.lower()
            if any(marker in url for marker in ["/sign-in", "/login", "auth", "sso"]):
                if not action_prompted:
                    action_prompted = True
                    self.require_action_signal.emit(
                        "Ramp 下载链接要求登录。请在弹出的浏览器中手动完成登录、SSO 或 MFA，程序会自动继续等待下载。"
                    )
                self._wait(2)
                continue

            if self.detect_ramp_manual_challenge(page) and not action_prompted:
                action_prompted = True
                self.require_action_signal.emit(
                    "Ramp 下载链接需要 MFA、验证码或设备验证。请在弹出的浏览器中手动完成验证，程序会自动继续等待下载。"
                )

            try:
                with page.expect_download(timeout=6000) as download_info:
                    self.click_first_visible(
                        page, download_selectors, timeout=5000, description="Ramp 下载链接"
                    )
                return download_info.value
            except Exception as e:
                last_error = e

            self.emit_progress(
                "Ramp 下载页面尚未触发下载，继续等待当前页面，不再重复打开下载链接。"
            )
            self._wait(2)

        self.capture_debug(page, "ramp_zip_download_missing")
        raise RuntimeError(f"打开 Ramp 下载链接后未捕获到 ZIP 下载。最后错误: {last_error}")

    def validate_ramp_zip(self, path):
        if not os.path.exists(path) or os.path.getsize(path) <= 0:
            raise RuntimeError("Ramp ZIP 文件为空或不存在。")
        if not zipfile.is_zipfile(path):
            raise RuntimeError("Ramp 下载文件不是有效 ZIP。")

    def extract_ramp_csv(self, zip_path):
        self.validate_ramp_zip(zip_path)
        with zipfile.ZipFile(zip_path) as archive:
            csv_infos = []
            for info in archive.infolist():
                normalized = info.filename.replace("\\", "/")
                if normalized.startswith("/") or ".." in normalized.split("/"):
                    raise RuntimeError(f"Ramp ZIP 包含不安全路径: {info.filename}")
                if not info.is_dir() and normalized.lower().endswith(".csv"):
                    csv_infos.append(info)
            if not csv_infos:
                raise RuntimeError("Ramp ZIP 中未找到 CSV 文件。")
            csv_infos.sort(key=lambda item: (item.file_size, item.date_time), reverse=True)
            selected = csv_infos[0]
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            csv_path = os.path.join(self.download_dir, f"ramp_export_{timestamp}.csv")
            with archive.open(selected) as src, open(csv_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
        if not os.path.exists(csv_path) or os.path.getsize(csv_path) <= 0:
            raise RuntimeError("解压后的 Ramp CSV 文件为空。")
        self.emit_progress(f"Ramp CSV 已解压: {csv_path}")
        return csv_path

    def normalize_ramp_export_to_csv(self, export_path):
        ext = os.path.splitext(export_path)[1].lower()
        if ext == ".zip":
            return self.extract_ramp_csv(export_path)
        if ext == ".csv":
            return export_path
        if ext in {".xlsx", ".xlsm"}:
            csv_path = os.path.join(
                self.download_dir,
                f"ramp_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
            )
            df = pd.read_excel(export_path, header=None, engine="openpyxl")
            df.to_csv(csv_path, index=False, header=False, encoding="utf-8-sig")
            self.emit_progress(f"Ramp Excel 已转换为 CSV: {csv_path}")
            return csv_path
        if self.looks_like_csv_file(export_path):
            csv_path = os.path.splitext(export_path)[0] + ".csv"
            os.replace(export_path, csv_path)
            return csv_path
        raise RuntimeError(f"无法解析 Ramp 下载文件: {export_path}")

    def read_ramp_csv_rows(self, csv_path):
        last_error = None
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "gbk"):
            try:
                with open(csv_path, newline="", encoding=encoding) as f:
                    rows = [row[:RAMP_EXPORT_MAX_COL] for row in csv.reader(f)]
                rows = [
                    row + [""] * (RAMP_EXPORT_MAX_COL - len(row))
                    for row in rows
                    if any(clean_text(cell) for cell in row)
                ]
                if len(rows) <= 1:
                    raise RuntimeError("Ramp CSV 只包含表头或为空。")
                return rows
            except UnicodeDecodeError as e:
                last_error = e
                continue
        raise RuntimeError(f"无法识别 Ramp CSV 编码: {last_error}")

    def merge_csv_into_workbook(self, csv_path, target_path, calculate=True):
        if not os.path.exists(target_path):
            raise RuntimeError(f"未找到目标工作簿: {target_path}")
        rows = self.read_ramp_csv_rows(csv_path)
        backup_path = os.path.join(
            self.backup_dir,
            f"Lark&Ramp_before_ramp_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsm",
        )

        app = None
        target_wb = None
        temp_dir = None
        lock_acquired = False
        try:
            self.emit_progress("Ramp 正在等待 Excel 写入锁...")
            lock_acquired = EXCEL_WRITE_LOCK.acquire(timeout=600)
            if not lock_acquired:
                raise RuntimeError("等待 Excel 写入锁超时，请稍后重试。")
            shutil.copy2(target_path, backup_path)
            self.emit_progress(f"已创建 Ramp 写入前备份: {backup_path}")
            import xlwings as xw  # type: ignore[import-not-found]

            temp_dir = tempfile.mkdtemp(prefix="ramp_refresh_")
            local_target_path = os.path.join(temp_dir, LARK_TARGET_WORKBOOK_NAME)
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

            target_wb = app.books.open(local_target_path, update_links=False, read_only=False)
            if getattr(target_wb.api, "ReadOnly", False):
                raise RuntimeError(
                    "目标工作簿当前为只读状态，可能已在 Excel 中打开或被云盘同步锁定。请关闭该工作簿后重试。"
                )
            target_sheet = target_wb.sheets[RAMP_TARGET_SHEET_NAME]
            used_last_row = max(target_sheet.used_range.last_cell.row, len(rows))
            self.emit_progress(f"正在覆盖 Ramp 工作表 A:BE，共 {len(rows)} 行...")
            target_sheet.range((1, 1), (used_last_row, RAMP_EXPORT_MAX_COL)).clear_contents()
            target_sheet.range((1, 1), (len(rows), RAMP_EXPORT_MAX_COL)).value = rows
            if calculate:
                try:
                    target_wb.api.Application.Calculate()
                    target_wb.api.Application.CalculateUntilAsyncQueriesDone()
                except Exception:
                    pass
            self.save_target_workbook(target_wb)
            target_wb.api.Saved = True
            target_wb.api.Close(SaveChanges=False)
            target_wb = None
            shutil.copy2(local_target_path, target_path)
            self.emit_progress("Ramp 数据已写入 Lark&Ramp.xlsm。")
        except Exception as e:
            raise RuntimeError(f"写入 Ramp 数据失败，已保留备份 {backup_path}。错误: {e}") from e
        finally:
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

    def cleanup_success_files(self):
        for path in [self.extracted_csv_path, self.downloaded_zip_path]:
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except Exception:
                    pass

    def cleanup_link_exports(self):
        for path in self.link_export_paths:
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except Exception:
                    pass
