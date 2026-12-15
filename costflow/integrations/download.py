"""Attachment/document download worker (Playwright).

Extracted verbatim from ``CostFlow.py``.
"""

import hashlib
import os
import shutil
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from PyQt6.QtCore import QThread, pyqtSignal

from costflow.paths import chrome_profile_dir
from costflow.services.browser_runtime import launch_persistent
from costflow.services.error_guard import record_error_diagnostic
from costflow.text_utils import build_task_dir, clean_text, parse_int, safe_folder_name


def download_event(
    message_key: str,
    *,
    severity: str = "info",
    diagnostics_id: str = "",
    **params,
) -> dict[str, object]:
    """Build a language-neutral event for the desktop download presenter."""

    return {
        "message_key": str(message_key),
        "severity": str(severity),
        "diagnostics_id": str(diagnostics_id),
        "params": dict(params),
    }


def download_error_event(
    message_key: str,
    exc: BaseException,
    *,
    context: str,
    **params,
) -> dict[str, object]:
    """Log the private cause and expose only its diagnostic identity to the UI."""

    return download_event(
        message_key,
        severity="error",
        diagnostics_id=record_error_diagnostic(exc, context=context),
        **params,
    )


class DownloadWorker(QThread):
    update_task_status = pyqtSignal(int, object)
    update_file_count = pyqtSignal(int, int)  # 网页识别数量
    update_actual_count = pyqtSignal(int, int)  # 新增：实际成功下载的数量
    update_validation = pyqtSignal(int, object)  # 新增：数量校验状态
    update_task_progress = pyqtSignal(int, int, int)
    update_global_stats = pyqtSignal(int, int, int, int, int, float)
    log_msg = pyqtSignal(object)
    require_login_signal = pyqtSignal()
    finished_signal = pyqtSignal()

    def __init__(self, task_data, save_base_dir, show_browser=False):
        super().__init__()
        self.task_data = task_data
        self.save_base_dir = save_base_dir
        self.show_browser = show_browser
        self.is_running = True
        self.is_paused = False
        self.total_success = 0
        self.completed_tasks = 0
        self.failed_tasks = 0
        self.skipped_tasks = 0
        self.start_time = 0

        self.profile_dir = os.path.join(chrome_profile_dir(), "lark")
        self.ramp_profile_dir = os.path.join(chrome_profile_dir(), "ramp_manual")
        os.makedirs(self.profile_dir, exist_ok=True)
        os.makedirs(self.ramp_profile_dir, exist_ok=True)

    def wait_if_paused(self):
        while self.is_running and self.is_paused:
            time.sleep(0.3)
        return self.is_running

    def is_login_page(self, page):
        current_url = page.url.lower()
        if "passport.larksuite.com" in current_url or "login" in current_url:
            return True

        login_indicators = [
            "text=登录",
            "text=扫码登录",
            "text=继续使用飞书",
            "text=Continue with Lark",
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

    def wait_for_login(self, page, timeout=300):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.is_running:
                return False
            try:
                page.wait_for_load_state("domcontentloaded", timeout=2000)
            except Exception:
                pass
            if not self.is_login_page(page):
                return True
            time.sleep(1)
        return False

    def is_ramp_login_page(self, page):
        current_url = page.url.lower()
        if "login" in current_url or "signin" in current_url or "sso" in current_url:
            return True
        indicators = [
            "input[type='password']",
            "text=/Sign in/i",
            "text=/Log in/i",
            "text=/Continue with/i",
            "text=/Single sign-on/i",
            "text=/Verify/i",
        ]
        for selector in indicators:
            try:
                if page.locator(selector).first.is_visible(timeout=500):
                    return True
            except Exception:
                continue
        return False

    def wait_for_ramp_login(self, page, timeout=300):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.is_running:
                return False
            try:
                page.wait_for_load_state("domcontentloaded", timeout=2000)
            except Exception:
                pass
            if not self.is_ramp_login_page(page):
                return True
            time.sleep(1)
        return False

    def emit_global_stats(self):
        total_tasks = len(self.task_data)
        remaining_tasks = max(
            total_tasks - self.completed_tasks - self.failed_tasks - self.skipped_tasks, 0
        )
        elapsed = time.time() - self.start_time if self.start_time else 0
        self.update_global_stats.emit(
            self.total_success,
            self.completed_tasks,
            self.failed_tasks,
            self.skipped_tasks,
            remaining_tasks,
            elapsed,
        )

    def get_task_dir(self, task):
        if task.get("target_dirs"):
            return task["target_dirs"][0]
        return build_task_dir(self.save_base_dir, task)

    def complete_local_archive(self, task):
        from costflow.integrations.download_archive import copy_download_targets

        task["_download_complete"] = True
        failures = copy_download_targets(task, self.save_base_dir, is_running=lambda: self.is_running)
        if failures:
            event = download_event("download.copy.failed", severity="error",
                                   document_id=task.get("process_id", ""), count=len(failures))
            self.log_msg.emit(event)
            self.update_task_status.emit(task.get("row_idx", 0), event)
            return False
        return True

    def is_task_already_downloaded(self, task, expected_count=0):
        target_dir = self.get_task_dir(task)
        if not os.path.isdir(target_dir):
            return False
        existing_count = self.count_existing_files(target_dir)
        if existing_count == 0:
            return False
        if expected_count <= 0:
            return False
        return existing_count >= expected_count

    def count_existing_files(self, target_dir):
        if not os.path.isdir(target_dir):
            return 0
        return sum(
            1 for name in os.listdir(target_dir) if os.path.isfile(os.path.join(target_dir, name))
        )

    def remove_empty_task_dir(self, task):
        target_dir = self.get_task_dir(task)
        try:
            if os.path.isdir(target_dir) and self.count_existing_files(target_dir) == 0:
                os.rmdir(target_dir)
        except OSError:
            pass

    def safe_save_download(self, download, target_dir):
        original_filename = download.suggested_filename
        if (not original_filename or safe_folder_name(original_filename) != original_filename):
            raise ValueError("attachment filename is not a safe local filename")
        directory = Path(target_dir).resolve()
        save_path = directory / original_filename
        if not save_path.resolve().is_relative_to(directory):
            raise ValueError("attachment destination is outside its task directory")
        source = Path(download.path())
        if not self.is_running:
            raise RuntimeError("download cancelled")
        with source.open("rb") as incoming:
            digest = hashlib.file_digest(incoming, "sha256").digest()
            incoming.seek(0)
            if save_path.exists():
                with save_path.open("rb") as existing:
                    if hashlib.file_digest(existing, "sha256").digest() == digest:
                        return original_filename, False
                raise FileExistsError("a different attachment already uses this filename")
            created = False
            try:
                with save_path.open("xb") as outgoing:
                    created = True
                    shutil.copyfileobj(incoming, outgoing)
                with save_path.open("rb") as saved:
                    if hashlib.file_digest(saved, "sha256").digest() != digest:
                        raise OSError("downloaded attachment hash mismatch")
            except BaseException:
                if created:
                    save_path.unlink(missing_ok=True)
                raise
        return original_filename, True

    @staticmethod
    def remember_download(task, filename, target_dir):
        """Archive only files verified for this task, not unrelated directory contents."""
        path = Path(target_dir, filename).resolve()
        with path.open("rb") as saved:
            digest = hashlib.file_digest(saved, "sha256").hexdigest()
        files = dict(task.get("_download_files", ()))
        files[str(path)] = digest
        task["_download_files"] = list(files.items())

    def scan_targets_until_stable(self, page, rounds=3, pause=1.5):
        best_targets = []
        stable_rounds = 0
        previous_count = -1
        for _ in range(12):
            if not self.is_running:
                break
            current_targets = self.collect_download_targets(page)
            current_count = len(current_targets)
            if current_count > len(best_targets):
                best_targets = current_targets
            if current_count == previous_count:
                stable_rounds += 1
            else:
                stable_rounds = 0
            if stable_rounds >= rounds:
                break
            previous_count = current_count
            time.sleep(pause)
        return best_targets

    def wait_for_document_ready(self, page, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.is_running:
                return False
            try:
                page.wait_for_load_state("domcontentloaded", timeout=3000)
            except Exception:
                pass
            if self.is_login_page(page):
                return False
            targets = self.collect_download_targets(page)
            if targets:
                return True
            time.sleep(1)
        return True

    def collect_download_targets(self, page):
        scan_script = """
() => {
    const keys = new Set(['下载', 'download', '下載']);
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null);
    const targets = [];
    const seen = new Set();
    let node;
    while ((node = walker.nextNode())) {
        const text = (node.nodeValue || '').trim();
        if (!text || !keys.has(text.toLowerCase())) continue;
        let clickable = node.parentElement;
        if (!clickable) continue;
        for (let i = 0; i < 5 && clickable; i += 1) {
            const style = window.getComputedStyle(clickable);
            const rect = clickable.getBoundingClientRect();
            const clickableLike = clickable.tagName === 'BUTTON' || clickable.tagName === 'A' || clickable.getAttribute('role') === 'button' || typeof clickable.onclick === 'function' || clickable.tabIndex >= 0;
            if (style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0 && clickableLike) break;
            clickable = clickable.parentElement;
        }
        if (!clickable) continue;
        const rect = clickable.getBoundingClientRect();
        const key = [text, Math.round(rect.left), Math.round(rect.top), Math.round(rect.width), Math.round(rect.height)].join('|');
        if (seen.has(key)) continue;
        seen.add(key);
        targets.push({ key: key, text: text });
    }
    return targets;
}
"""
        try:
            return page.evaluate(scan_script)
        except Exception:
            return []

    def click_target_via_dom(self, page, target_key):
        click_script = """
(targetKey) => {
    const keys = new Set(['下载', 'download', '下載']);
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null);
    const seen = new Set();
    let node;
    while ((node = walker.nextNode())) {
        const text = (node.nodeValue || '').trim();
        if (!text || !keys.has(text.toLowerCase())) continue;
        let clickable = node.parentElement;
        if (!clickable) continue;
        for (let i = 0; i < 5 && clickable; i += 1) {
            const style = window.getComputedStyle(clickable);
            const rect = clickable.getBoundingClientRect();
            const clickableLike = clickable.tagName === 'BUTTON' || clickable.tagName === 'A' || clickable.getAttribute('role') === 'button' || typeof clickable.onclick === 'function' || clickable.tabIndex >= 0;
            if (style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0 && clickableLike) break;
            clickable = clickable.parentElement;
        }
        if (!clickable) continue;
        const rect = clickable.getBoundingClientRect();
        const key = [text, Math.round(rect.left), Math.round(rect.top), Math.round(rect.width), Math.round(rect.height)].join('|');
        if (seen.has(key)) continue;
        seen.add(key);
        if (key !== targetKey) continue;
        clickable.scrollIntoView({ block: 'center', inline: 'center' });
        const nextRect = clickable.getBoundingClientRect();
        const clientX = nextRect.left + nextRect.width / 2;
        const clientY = nextRect.top + nextRect.height / 2;
        const options = { bubbles: true, cancelable: true, composed: true, clientX, clientY };
        clickable.dispatchEvent(new MouseEvent('mouseover', options));
        clickable.dispatchEvent(new MouseEvent('mousedown', options));
        clickable.dispatchEvent(new MouseEvent('mouseup', options));
        clickable.dispatchEvent(new MouseEvent('click', options));
        return true;
    }
    return false;
}
"""
        return page.evaluate(click_script, target_key)

    def trigger_download(self, context, page, target, target_dir):
        target_key = target.get("key")
        target_text = target.get("text", "下载")
        try:
            with page.expect_download(timeout=15000) as download_info:
                clicked = self.click_target_via_dom(page, target_key)
                if not clicked:
                    raise RuntimeError(f"未能在页面中重新定位下载入口: {target_text}")
            download = download_info.value
        except Exception:
            new_page = None
            try:
                with context.expect_page(timeout=8000) as page_info:
                    clicked = self.click_target_via_dom(page, target_key)
                    if not clicked:
                        raise RuntimeError(f"未能在页面中重新定位下载入口: {target_text}")
                new_page = page_info.value
                new_page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                new_page = None

            if new_page is None:
                raise RuntimeError(
                    "点击后既没有直接下载，也没有打开可处理的新页面"
                ) from None

            preview_targets = self.collect_download_targets(new_page)
            if not preview_targets:
                raise RuntimeError("预览页已打开，但未找到下载文本入口") from None

            preview_target = preview_targets[0]
            with new_page.expect_download(timeout=20000) as download_info:
                clicked = self.click_target_via_dom(new_page, preview_target.get("key"))
                if not clicked:
                    raise RuntimeError("预览页已打开，但点击下载入口失败") from None
            download = download_info.value

        original_filename, is_saved = self.safe_save_download(download, target_dir)
        return original_filename, is_saved

    def launch_ramp_download_context(self, playwright, headless):
        return launch_persistent(
            playwright,
            user_data_dir=self.ramp_profile_dir,
            headless=headless,
            accept_downloads=True,
            viewport={"width": 1280, "height": 900},
            locale="en-US",
            timezone_id="America/Los_Angeles",
        )

    def collect_ramp_receipt_targets(self, page):
        selectors = [
            ".RyuFileThumbnailStack-tVPWk",
            "[class*='RyuFileThumbnailStack']",
            ".RyuFileThumbnail",
            "[class*='RyuFileThumbnail']",
        ]
        for selector in selectors:
            try:
                locators = page.locator(selector)
                count = locators.count()
            except Exception:
                continue
            targets = []
            for index in range(count):
                try:
                    locator = locators.nth(index)
                    if locator.is_visible(timeout=500):
                        targets.append(
                            {
                                "index": index,
                                "selector": selector,
                                "key": f"{selector}|{index}",
                                "text": "Download receipt",
                            }
                        )
                except Exception:
                    continue
            if targets:
                return targets
        try:
            text_targets = page.evaluate(
                """
() => {
  const out = [];
  const seen = new Set();
  const nodes = Array.from(document.querySelectorAll("button, [role='button'], a, [aria-label], [title]"));
  for (const el of nodes) {
    const text = `${el.innerText || ''} ${el.getAttribute('aria-label') || ''} ${el.getAttribute('title') || ''}`.trim();
    if (!/receipt|download/i.test(text)) continue;
    const rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) continue;
    const key = [text, Math.round(rect.left), Math.round(rect.top)].join('|');
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({selector: "__text__", index: out.length, key, text});
  }
  return out;
}
                """
            )
            if text_targets:
                return text_targets
        except Exception:
            pass
        return []

    def wait_for_ramp_receipts_ready(self, page, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.is_running:
                return False
            if self.is_ramp_login_page(page):
                return False
            if self.collect_ramp_receipt_targets(page):
                return True
            time.sleep(1)
        return True

    def find_ramp_download_receipt_option(self, page, timeout=5000):
        selectors = [
            ".RyuListViewOptionRoot-cshhsC:has-text('Download receipt')",
            "[class*='RyuListViewOptionRoot']:has-text('Download receipt')",
            "[role='menuitem']:has-text('Download receipt')",
            "button:has-text('Download receipt')",
            "text=/Download receipt/i",
        ]
        deadline = time.time() + timeout / 1000
        last_error = None
        while time.time() < deadline:
            for selector in selectors:
                try:
                    locator = page.locator(selector).first
                    locator.wait_for(state="visible", timeout=500)
                    return locator
                except Exception as e:
                    last_error = e
            time.sleep(0.2)
        raise RuntimeError(f"未找到 Download receipt 按钮: {last_error}")

    def open_ramp_receipt_menu(self, page):
        menu_selectors = [
            "button[aria-label*='More']",
            "button[aria-label*='more']",
            "[role='button'][aria-label*='More']",
            "[role='button'][aria-label*='more']",
            "button[title*='More']",
            "[role='button'][title*='More']",
            "[data-testid*='more' i]",
            "[class*='more' i]",
            "button:has-text('...')",
            "button:has-text('⋯')",
            "button:has-text('…')",
        ]
        for selector in menu_selectors:
            try:
                locators = page.locator(selector)
                count = min(locators.count(), 20)
            except Exception:
                continue
            for index in range(count):
                try:
                    locator = locators.nth(index)
                    if not locator.is_visible(timeout=300):
                        continue
                    locator.scroll_into_view_if_needed(timeout=2000)
                    locator.click(timeout=3000)
                    try:
                        self.find_ramp_download_receipt_option(page, timeout=1500)
                        return True
                    except Exception:
                        continue
                except Exception:
                    continue
        return False

    def trigger_ramp_receipt_download(self, page, target, target_dir):
        if target.get("selector") == "__text__":
            with page.expect_download(timeout=30000) as download_info:
                page.get_by_text(target.get("text", ""), exact=False).first.click(timeout=5000)
            download = download_info.value
            original_filename, is_saved = self.safe_save_download(download, target_dir)
            return original_filename, is_saved
        locator = page.locator(target["selector"]).nth(target["index"])
        locator.scroll_into_view_if_needed(timeout=5000)
        locator.click(timeout=5000)
        time.sleep(0.8)
        try:
            option = self.find_ramp_download_receipt_option(page, timeout=1500)
        except Exception:
            if not self.open_ramp_receipt_menu(page):
                raise
            option = self.find_ramp_download_receipt_option(page, timeout=5000)
        with page.expect_download(timeout=30000) as download_info:
            option.click(timeout=5000)
        download = download_info.value
        original_filename, is_saved = self.safe_save_download(download, target_dir)
        return original_filename, is_saved

    def process_ramp_task(self, playwright, task):
        row_idx = task.get("row_idx", 0)
        ramp_id = clean_text(task.get("process_id", ""))
        url = clean_text(task.get("link", ""))
        expected_count_sys = parse_int(task.get("attachment_count", 0))
        context = None
        page = None
        try:
            self.update_task_status.emit(
                row_idx, download_event("download.task.visiting", source="Ramp")
            )
            context = self.launch_ramp_download_context(playwright, headless=not self.show_browser)
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            time.sleep(2)
            if self.is_ramp_login_page(page):
                self.log_msg.emit(
                    download_event("download.log.authorization_required", source="Ramp")
                )
                self.update_task_status.emit(
                    row_idx,
                    download_event("download.task.waiting_for_login", source="Ramp"),
                )
                if not self.show_browser:
                    context.close()
                    context = self.launch_ramp_download_context(playwright, headless=False)
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto(url, wait_until="domcontentloaded", timeout=60000)
                self.require_login_signal.emit()
                if not self.wait_for_ramp_login(page):
                    self.update_task_status.emit(
                        row_idx,
                        download_event(
                            "download.task.login_timeout",
                            severity="error",
                            source="Ramp",
                        ),
                    )
                    self.update_validation.emit(
                        row_idx,
                        download_event(
                            "download.validation.login_timeout", severity="error"
                        ),
                    )
                    self.failed_tasks += 1
                    self.emit_global_stats()
                    return
                if not self.show_browser:
                    context.close()
                    context = self.launch_ramp_download_context(playwright, headless=True)
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    time.sleep(2)

            self.wait_for_ramp_receipts_ready(page)
            targets = self.collect_ramp_receipt_targets(page)
            file_count_web = len(targets)
            self.update_file_count.emit(row_idx, file_count_web)
            target_download_count = max(expected_count_sys, file_count_web)
            if target_download_count == 0:
                self.update_actual_count.emit(row_idx, 0)
                self.update_task_status.emit(
                    row_idx,
                    download_event(
                        "download.task.no_download_entry",
                        severity="error",
                        source="Ramp",
                    ),
                )
                self.update_validation.emit(
                    row_idx,
                    download_event(
                        "download.validation.no_attachment", severity="error"
                    ),
                )
                self.remove_empty_task_dir(task)
                self.failed_tasks += 1
                self.emit_global_stats()
                return

            target_dir = self.get_task_dir(task)
            os.makedirs(target_dir, exist_ok=True)
            downloaded_in_task = 0
            skipped_same_name = 0
            failed_in_task = 0
            self.update_task_status.emit(
                row_idx, download_event("download.task.downloading", source="Ramp")
            )
            for target in targets:
                if not self.is_running:
                    break
                if not self.wait_if_paused():
                    break
                try:
                    filename, is_saved = self.trigger_ramp_receipt_download(
                        page, target, target_dir
                    )
                    self.remember_download(task, filename, target_dir)
                    if is_saved:
                        downloaded_in_task += 1
                        self.total_success += 1
                        self.log_msg.emit(
                            download_event(
                                "download.log.file_saved",
                                source="Ramp",
                                document_id=ramp_id,
                                filename=filename,
                            )
                        )
                    else:
                        skipped_same_name += 1
                        self.log_msg.emit(
                            download_event(
                                "download.log.file_duplicate",
                                source="Ramp",
                                document_id=ramp_id,
                                filename=filename,
                            )
                        )
                    current_actual = downloaded_in_task + skipped_same_name
                    self.update_actual_count.emit(row_idx, current_actual)
                    self.update_task_progress.emit(
                        row_idx, current_actual, max(target_download_count, current_actual)
                    )
                    self.emit_global_stats()
                    time.sleep(1)
                except Exception as e:
                    failed_in_task += 1
                    self.log_msg.emit(
                        download_error_event(
                            "download.log.file_failed",
                            e,
                            context=f"download.ramp.file document={ramp_id}",
                            source="Ramp",
                            document_id=ramp_id,
                        )
                    )

            final_actual = downloaded_in_task + skipped_same_name
            self.update_actual_count.emit(row_idx, final_actual)
            if final_actual < target_download_count:
                self.failed_tasks += 1
                if final_actual == 0:
                    self.remove_empty_task_dir(task)
                self.update_task_status.emit(
                    row_idx,
                    download_event(
                        "download.task.count_mismatch",
                        severity="error",
                        expected=target_download_count,
                        actual=final_actual,
                    ),
                )
                self.update_validation.emit(
                    row_idx,
                    download_event("download.validation.missing", severity="error"),
                )
            else:
                if not self.complete_local_archive(task):
                    self.failed_tasks += 1
                    self.emit_global_stats()
                    return
                self.completed_tasks += 1
                self.update_validation.emit(
                    row_idx, download_event("download.validation.match")
                )
                self.update_task_status.emit(
                    row_idx,
                    download_event(
                        "download.task.complete",
                        source="Ramp",
                        downloaded=downloaded_in_task,
                        skipped=skipped_same_name,
                        failed=failed_in_task,
                    ),
                )
            self.emit_global_stats()
        except Exception as e:
            failure = download_error_event(
                "download.task.failed",
                e,
                context=f"download.ramp.task document={ramp_id}",
                source="Ramp",
            )
            self.update_task_status.emit(row_idx, failure)
            self.update_validation.emit(
                row_idx,
                download_event("download.validation.interrupted", severity="error"),
            )
            self.failed_tasks += 1
            self.log_msg.emit(failure)
            self.emit_global_stats()
        finally:
            if context:
                try:
                    context.close()
                except Exception:
                    pass

    def _download_approval(self, task):
        """Use a fresh file grant, never browser-scrape an approval app link."""
        import tempfile
        from types import SimpleNamespace

        import httpx

        from costflow.integrations.native_attachments import signed_approval_file

        index = task["row_idx"]
        files = self.resolve_approval_files(task)
        if not files or len(files) != parse_int(task.get("attachment_count", 0)):
            raise ValueError("approval attachment count changed")
        self.update_file_count.emit(index, len(files))
        target = self.get_task_dir(task)
        Path(target).mkdir(parents=True, exist_ok=True)
        downloaded = 0
        with httpx.Client(timeout=60, follow_redirects=False) as client, tempfile.TemporaryDirectory() as work:
            temp = Path(work, "file")
            for number, item in enumerate(files, 1):
                if not self.is_running or not self.wait_if_paused() or not signed_approval_file(item["url"]):
                    raise ValueError("approval attachment unavailable")
                with client.stream("GET", item["url"]) as response:
                    kind = response.headers.get("content-type", "").split(";")[0].lower()
                    if response.status_code != 200 or kind in {"application/json", "text/html", "text/xml"}:
                        raise ValueError("approval attachment unavailable")
                    size = 0
                    with temp.open("wb") as out:
                        for chunk in response.iter_bytes(65536):
                            size += len(chunk)
                            if not self.is_running or size > 256 * 1024 * 1024:
                                raise ValueError("approval attachment interrupted")
                            out.write(chunk)
                    if not size:
                        raise ValueError("empty approval attachment")
                    extension = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg",
                                 "image/jpg": ".jpg"}.get(kind, ".bin")
                caption = safe_folder_name(item.get("name"), "attachment" + extension)
                name = safe_folder_name(f"{task['process_id']}-{number:02d}-{caption}")[:180]
                filename, saved = self.safe_save_download(
                    SimpleNamespace(suggested_filename=name, path=lambda: temp), target)
                self.remember_download(task, filename, target)
                downloaded += int(saved)
                self.update_actual_count.emit(index, number)
                self.update_task_progress.emit(index, number, len(files))
        if not self.complete_local_archive(task):
            self.failed_tasks += 1
            return
        self.completed_tasks += 1
        self.update_validation.emit(index, download_event("download.validation.match"))
        self.update_task_status.emit(index, download_event("download.task.complete", source="Lark",
                                     downloaded=downloaded, skipped=len(files) - downloaded, failed=0))

    def run(self):
        self.start_time = time.time()
        if self.task_data and all(task.get("_download_complete") for task in self.task_data):
            try:
                for task in self.task_data:
                    if not self.is_running:
                        break
                    if self.complete_local_archive(task):
                        self.completed_tasks += 1
                    else:
                        self.failed_tasks += 1
                if not self.failed_tasks and self.is_running:
                    self.log_msg.emit(download_event("download.copy.complete"))
            except Exception as exc:
                self.log_msg.emit(download_error_event("download.log.engine_failed", exc,
                                                       context="download.local_archive.retry"))
            finally:
                self.finished_signal.emit()
            return
        try:
            from contextlib import nullcontext

            from costflow.integrations.native_attachments import APPROVAL_LINK

            native_only = all(str(t.get("link") or "").startswith(APPROVAL_LINK)
                              and t.get("source_type") != "Ramp" for t in self.task_data)
            with (nullcontext() if native_only else sync_playwright()) as p:
                context = None
                if not native_only:
                    self.log_msg.emit(download_event("download.log.browser_starting"))
                    context = launch_persistent(
                        p,
                        user_data_dir=self.profile_dir,
                        headless=not self.show_browser,
                        accept_downloads=True,
                        viewport={"width": 1280, "height": 800},
                    )
                    page = context.pages[0] if context.pages else context.new_page()

                for task in self.task_data:
                    if not self.is_running:
                        break
                    if not self.wait_if_paused():
                        break

                    if task.get("source_type") == "Ramp":
                        self.process_ramp_task(p, task)
                        continue

                    row_idx = task.get("row_idx", 0)
                    lark_id = clean_text(task.get("process_id", ""))
                    url = clean_text(task.get("link", ""))
                    expected_count_sys = parse_int(task.get("attachment_count", 0))
                    self.update_task_status.emit(
                        row_idx, download_event("download.task.visiting", source="Lark")
                    )

                    try:
                        if url.startswith(APPROVAL_LINK):
                            try:
                                self._download_approval(task)
                            except Exception:
                                # HTTP exceptions can contain the expiring file grant.
                                raise RuntimeError("approval attachment download unavailable") from None
                            self.emit_global_stats()
                            continue
                        page.goto(url, wait_until="domcontentloaded", timeout=45000)
                        time.sleep(2)

                        if self.is_login_page(page):
                            self.log_msg.emit(
                                download_event(
                                    "download.log.authorization_required", source="Lark"
                                )
                            )
                            self.update_task_status.emit(
                                row_idx,
                                download_event(
                                    "download.task.waiting_for_login", source="Lark"
                                ),
                            )

                            if not self.show_browser:
                                context.close()
                                context = launch_persistent(
                                    p,
                                    self.profile_dir,
                                    headless=False,
                                    viewport={"width": 1280, "height": 800},
                                )
                                page = context.pages[0] if context.pages else context.new_page()
                                page.goto(url)

                            self.require_login_signal.emit()

                            if not self.wait_for_login(page):
                                self.update_task_status.emit(
                                    row_idx,
                                    download_event(
                                        "download.task.login_timeout",
                                        severity="error",
                                        source="Lark",
                                    ),
                                )
                                self.update_validation.emit(
                                    row_idx,
                                    download_event(
                                        "download.validation.login_timeout",
                                        severity="error",
                                    ),
                                )
                                self.failed_tasks += 1
                                self.emit_global_stats()
                                continue

                            self.log_msg.emit(
                                download_event("download.log.login_restored")
                            )

                            if not self.show_browser:
                                context.close()
                                context = launch_persistent(
                                    p,
                                    self.profile_dir,
                                    headless=True,
                                    accept_downloads=True,
                                    viewport={"width": 1280, "height": 800},
                                )
                                page = context.pages[0] if context.pages else context.new_page()

                            page.goto(url, wait_until="domcontentloaded")
                            time.sleep(2)

                        target_dir = self.get_task_dir(task)
                        os.makedirs(target_dir, exist_ok=True)

                        self.wait_for_document_ready(page)
                        download_targets = self.scan_targets_until_stable(page)
                        file_count_web = len(download_targets)  # 网页上实际扫到的数量

                        self.update_file_count.emit(row_idx, file_count_web)

                        # 核心防错逻辑：目标需下载量 = MAX(系统输入量, 网页识别量)
                        # 宁可多下，不可少下
                        target_download_count = max(expected_count_sys, file_count_web)

                        # 如果本身就没提取到链接，且系统给的数量也是0
                        if target_download_count == 0:
                            self.update_actual_count.emit(row_idx, 0)
                            self.update_task_status.emit(
                                row_idx,
                                download_event(
                                    "download.task.no_download_entry",
                                    severity="error",
                                    source="Lark",
                                ),
                            )
                            self.update_validation.emit(
                                row_idx,
                                download_event(
                                    "download.validation.no_attachment",
                                    severity="error",
                                ),
                            )
                            self.remove_empty_task_dir(task)
                            self.failed_tasks += 1
                            self.emit_global_stats()
                            self.log_msg.emit(
                                download_event(
                                    "download.log.no_download_entry",
                                    source="Lark",
                                    document_id=lark_id,
                                )
                            )
                            continue

                        # Existing file counts do not prove attachment identity.
                        downloaded_in_task = 0
                        skipped_same_name = 0
                        failed_in_task = 0
                        self.update_task_status.emit(
                            row_idx,
                            download_event("download.task.downloading", source="Lark"),
                        )

                        processed_keys = set()
                        retry_counts = {}
                        max_retry_per_target = 3
                        stable_no_new_rounds = 0

                        while self.is_running and stable_no_new_rounds < 4:
                            if not self.wait_if_paused():
                                break
                            current_targets = self.scan_targets_until_stable(
                                page, rounds=1, pause=1
                            )

                            available_targets = []
                            for target in current_targets:
                                key = target.get("key")
                                if (
                                    not key
                                    or key in processed_keys
                                    or retry_counts.get(key, 0) >= max_retry_per_target
                                ):
                                    continue
                                available_targets.append(target)

                            if not available_targets:
                                stable_no_new_rounds += 1
                                time.sleep(2)
                                continue

                            stable_no_new_rounds = 0
                            target = available_targets[0]
                            target_key = target.get("key")
                            target_text = target.get("text", "下载")

                            try:
                                filename, is_saved = self.trigger_download(
                                    context, page, target, target_dir
                                )
                                self.remember_download(task, filename, target_dir)

                                if is_saved:
                                    downloaded_in_task += 1
                                    self.total_success += 1
                                    self.log_msg.emit(
                                        download_event(
                                            "download.log.file_saved",
                                            source="Lark",
                                            document_id=lark_id,
                                            filename=filename,
                                        )
                                    )
                                else:
                                    skipped_same_name += 1
                                    self.log_msg.emit(
                                        download_event(
                                            "download.log.file_duplicate",
                                            source="Lark",
                                            document_id=lark_id,
                                            filename=filename,
                                        )
                                    )

                                processed_keys.add(target_key)

                                # 实时更新 UI 的实际数量与进度
                                current_actual = downloaded_in_task + skipped_same_name
                                self.update_actual_count.emit(row_idx, current_actual)

                                display_total = max(target_download_count, current_actual)
                                self.update_task_progress.emit(
                                    row_idx, current_actual, display_total
                                )
                                self.emit_global_stats()

                                time.sleep(1.5)

                            except Exception as download_error:
                                retry_counts[target_key] = retry_counts.get(target_key, 0) + 1
                                self.log_msg.emit(
                                    download_error_event(
                                        "download.log.target_failed",
                                        download_error,
                                        context=(
                                            "download.lark.target "
                                            f"document={lark_id} attempt={retry_counts[target_key]}"
                                        ),
                                        source="Lark",
                                        document_id=lark_id,
                                        target=target_text,
                                        attempt=retry_counts[target_key],
                                    )
                                )

                                if retry_counts[target_key] >= max_retry_per_target:
                                    failed_in_task += 1
                                    processed_keys.add(target_key)

                                time.sleep(2)

                        # 执行完毕后的严格二次复核
                        final_targets = self.scan_targets_until_stable(page, rounds=1, pause=1)
                        final_count_web = len(final_targets)
                        if final_count_web > target_download_count:
                            target_download_count = final_count_web
                            self.update_file_count.emit(row_idx, target_download_count)

                        final_actual = downloaded_in_task + skipped_same_name
                        self.update_actual_count.emit(row_idx, final_actual)

                        # 判断是否真实验收通过
                        if final_actual < target_download_count:
                            self.failed_tasks += 1
                            if final_actual == 0:
                                self.remove_empty_task_dir(task)
                            self.update_task_status.emit(
                                row_idx,
                                download_event(
                                    "download.task.count_mismatch",
                                    severity="error",
                                    expected=target_download_count,
                                    actual=final_actual,
                                ),
                            )
                            self.update_validation.emit(
                                row_idx,
                                download_event(
                                    "download.validation.missing", severity="error"
                                ),
                            )
                        else:
                            if not self.complete_local_archive(task):
                                self.failed_tasks += 1
                                self.emit_global_stats()
                                continue
                            self.completed_tasks += 1
                            self.update_validation.emit(
                                row_idx, download_event("download.validation.match")
                            )
                            self.update_task_status.emit(
                                row_idx,
                                download_event(
                                    "download.task.complete",
                                    source="Lark",
                                    downloaded=downloaded_in_task,
                                    skipped=skipped_same_name,
                                    failed=failed_in_task,
                                ),
                            )

                        self.emit_global_stats()

                    except Exception as e:
                        failure = download_error_event(
                            "download.task.failed",
                            e,
                            context=f"download.lark.task document={lark_id}",
                            source="Lark",
                        )
                        self.update_task_status.emit(row_idx, failure)
                        self.update_validation.emit(
                            row_idx,
                            download_event(
                                "download.validation.interrupted", severity="error"
                            ),
                        )
                        self.failed_tasks += 1
                        self.emit_global_stats()
                        self.log_msg.emit(failure)

                if context is not None:
                    context.close()
                self.log_msg.emit(download_event("download.log.queue_complete"))
                self.finished_signal.emit()

        except Exception as e:
            self.log_msg.emit(
                download_error_event(
                    "download.log.engine_failed",
                    e,
                    context="download.browser_engine.start",
                )
            )
            self.finished_signal.emit()

    def stop(self):
        self.is_running = False
        self.is_paused = False

    def pause(self):
        self.is_paused = True

    def resume(self):
        self.is_paused = False
