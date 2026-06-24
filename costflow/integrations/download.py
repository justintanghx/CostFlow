"""Attachment/document download worker (Playwright).

Extracted verbatim from ``CostFlow.py``.
"""

import os
import time

from playwright.sync_api import sync_playwright
from PyQt6.QtCore import QThread, pyqtSignal

from costflow.paths import chrome_profile_dir
from costflow.services.browser_runtime import launch_persistent
from costflow.text_utils import build_task_dir, clean_text, parse_int


def _status_with_cause(prefix: str, exc: BaseException) -> str:
    """G2(owner 2026-06-23): 下载失败的行状态格带上**真实原因**(截断 80 字), 让用户看到真因
    (如 Lark/Ramp 未登录、链接失效、网络超时), 而不是泛化的「执行异常」。Lark/Ramp 两路径共用。"""
    return f"{prefix}: {str(exc)[:80]}"


class DownloadWorker(QThread):
    update_task_status = pyqtSignal(int, str)
    update_file_count = pyqtSignal(int, int)  # 网页识别数量
    update_actual_count = pyqtSignal(int, int)  # 新增：实际成功下载的数量
    update_validation = pyqtSignal(int, str)  # 新增：数量校验状态
    update_task_progress = pyqtSignal(int, int, int)
    update_global_stats = pyqtSignal(int, int, int, int, int, float)
    log_msg = pyqtSignal(str)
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

        self.profile_dir = os.path.join(os.path.expanduser("~"), "Documents", "Lark_Auto_Profile")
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
        return build_task_dir(self.save_base_dir, task)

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
        save_path = os.path.join(target_dir, original_filename)
        if os.path.exists(save_path):
            return original_filename, False
        download.save_as(save_path)
        return original_filename, True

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
                raise RuntimeError("点击后既没有直接下载，也没有打开可处理的新页面")

            preview_targets = self.collect_download_targets(new_page)
            if not preview_targets:
                raise RuntimeError("预览页已打开，但未找到下载文本入口")

            preview_target = preview_targets[0]
            with new_page.expect_download(timeout=20000) as download_info:
                clicked = self.click_target_via_dom(new_page, preview_target.get("key"))
                if not clicked:
                    raise RuntimeError("预览页已打开，但点击下载入口失败")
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
            self.update_task_status.emit(row_idx, "正在访问 Ramp...")
            context = self.launch_ramp_download_context(playwright, headless=not self.show_browser)
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            time.sleep(2)
            if self.is_ramp_login_page(page):
                self.log_msg.emit("【权限校验】需 Ramp 授权，正在打开可视窗口...")
                self.update_task_status.emit(row_idx, "等待 Ramp 登录")
                if not self.show_browser:
                    context.close()
                    context = self.launch_ramp_download_context(playwright, headless=False)
                    page = context.pages[0] if context.pages else context.new_page()
                    page.goto(url, wait_until="domcontentloaded", timeout=60000)
                self.require_login_signal.emit()
                if not self.wait_for_ramp_login(page):
                    self.update_task_status.emit(row_idx, "❌ Ramp 登录等待超时")
                    self.update_validation.emit(row_idx, "❌ 登录超时")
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
                self.update_task_status.emit(row_idx, "❌ 未定位到 Ramp receipt")
                self.update_validation.emit(row_idx, "❌ 无附件")
                self.remove_empty_task_dir(task)
                self.failed_tasks += 1
                self.emit_global_stats()
                return

            target_dir = self.get_task_dir(task)
            os.makedirs(target_dir, exist_ok=True)
            existing_files = self.count_existing_files(target_dir)
            if existing_files >= target_download_count:
                self.update_actual_count.emit(row_idx, existing_files)
                self.update_task_status.emit(row_idx, "✅ 已存在，增量跳过")
                self.update_validation.emit(row_idx, "✅ 一致(跳过)")
                self.update_task_progress.emit(row_idx, existing_files, target_download_count)
                self.skipped_tasks += 1
                self.emit_global_stats()
                return

            downloaded_in_task = 0
            skipped_same_name = 0
            failed_in_task = 0
            self.update_task_status.emit(row_idx, "正在下载 Ramp receipt...")
            for target in targets:
                if not self.is_running:
                    break
                if not self.wait_if_paused():
                    break
                try:
                    filename, is_saved = self.trigger_ramp_receipt_download(
                        page, target, target_dir
                    )
                    if is_saved:
                        downloaded_in_task += 1
                        self.total_success += 1
                        self.log_msg.emit(f"Ramp 单据 {ramp_id} 下载成功: {filename}")
                    else:
                        skipped_same_name += 1
                        self.log_msg.emit(f"Ramp 单据 {ramp_id} 跳过同名文件: {filename}")
                    current_actual = downloaded_in_task + skipped_same_name
                    self.update_actual_count.emit(row_idx, current_actual)
                    self.update_task_progress.emit(
                        row_idx, current_actual, max(target_download_count, current_actual)
                    )
                    self.emit_global_stats()
                    time.sleep(1)
                except Exception as e:
                    failed_in_task += 1
                    self.log_msg.emit(f"Ramp 单据 {ramp_id} 下载 receipt 失败: {e}")

            final_actual = downloaded_in_task + skipped_same_name
            self.update_actual_count.emit(row_idx, final_actual)
            if final_actual < target_download_count:
                self.failed_tasks += 1
                if final_actual == 0:
                    self.remove_empty_task_dir(task)
                self.update_task_status.emit(
                    row_idx, f"❌ 数量不符(需{target_download_count}实{final_actual})"
                )
                self.update_validation.emit(row_idx, "❌ 缺失漏下")
            else:
                self.completed_tasks += 1
                self.update_validation.emit(row_idx, "✅ 一致")
                suffix = f" 含失败{failed_in_task}" if failed_in_task else ""
                self.update_task_status.emit(
                    row_idx,
                    f"✅ Ramp 下载完成 成功{downloaded_in_task} 跳过{skipped_same_name}{suffix}",
                )
            self.emit_global_stats()
        except Exception as e:
            # G2(owner 2026-06-23): 下载失败的状态格也带真实原因(与 Lark 路径一致), 不只吞进日志。
            self.update_task_status.emit(row_idx, _status_with_cause("❌ Ramp 执行异常", e))
            self.update_validation.emit(row_idx, "❌ 执行中断")
            self.failed_tasks += 1
            self.log_msg.emit(f"Ramp 单据 {ramp_id} 异常: {e}")
            self.emit_global_stats()
        finally:
            if context:
                try:
                    context.close()
                except Exception:
                    pass

    def run(self):
        self.start_time = time.time()
        try:
            with sync_playwright() as p:
                self.log_msg.emit("正在启动自动化专用浏览器引擎...")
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
                    self.update_task_status.emit(row_idx, "正在访问飞书...")

                    try:
                        page.goto(url, wait_until="domcontentloaded", timeout=45000)
                        time.sleep(2)

                        if self.is_login_page(page):
                            self.log_msg.emit("【权限校验】需飞书授权，临时唤醒可视窗口...")
                            self.update_task_status.emit(row_idx, "等待授权登录")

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
                                self.update_task_status.emit(row_idx, "❌ 登录等待超时")
                                self.update_validation.emit(row_idx, "❌ 登录超时")
                                self.failed_tasks += 1
                                self.emit_global_stats()
                                continue

                            self.log_msg.emit("✅ 登录成功！恢复后台工作模式...")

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
                            self.update_task_status.emit(row_idx, "❌ 未定位到下载入口")
                            self.update_validation.emit(row_idx, "❌ 无附件")
                            self.remove_empty_task_dir(task)
                            self.failed_tasks += 1
                            self.emit_global_stats()
                            self.log_msg.emit(f"单据 {lark_id} 页面内无下载入口。")
                            continue

                        # 如果文件夹里已经存在符合数量的文件
                        existing_files = self.count_existing_files(target_dir)
                        if existing_files >= target_download_count and target_download_count > 0:
                            self.update_actual_count.emit(row_idx, existing_files)
                            self.update_task_status.emit(row_idx, "✅ 已存在，增量跳过")
                            self.update_validation.emit(row_idx, "✅ 一致(跳过)")
                            self.update_task_progress.emit(
                                row_idx, existing_files, target_download_count
                            )
                            self.skipped_tasks += 1
                            self.emit_global_stats()
                            continue

                        downloaded_in_task = 0
                        skipped_same_name = 0
                        failed_in_task = 0
                        self.update_task_status.emit(row_idx, "正在下载附件...")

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

                                if is_saved:
                                    downloaded_in_task += 1
                                    self.total_success += 1
                                    self.log_msg.emit(f"单据 {lark_id} 下载成功: {filename}")
                                else:
                                    skipped_same_name += 1
                                    self.log_msg.emit(f"单据 {lark_id} 跳过同名文件: {filename}")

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
                                    f"单据 {lark_id} 点击“{target_text}”失败，第{retry_counts[target_key]}次: {str(download_error)}"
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
                            error_msg = f"❌ 数量不符(需{target_download_count}实{final_actual})"
                            self.update_task_status.emit(row_idx, error_msg)
                            self.update_validation.emit(row_idx, "❌ 缺失漏下")
                        else:
                            self.completed_tasks += 1
                            self.update_validation.emit(row_idx, "✅ 一致")
                            if failed_in_task > 0:
                                self.update_task_status.emit(
                                    row_idx,
                                    f"✅ 完成(含失败记录) 成功{downloaded_in_task} 跳过{skipped_same_name}",
                                )
                            else:
                                self.update_task_status.emit(
                                    row_idx,
                                    f"✅ 下载完成 成功{downloaded_in_task} 跳过{skipped_same_name}",
                                )

                        self.emit_global_stats()

                    except Exception as e:
                        # G2(owner 2026-06-23): 把**真实错误**带进行状态(原来只写「执行异常」, 真因只在
                        # 日志里, 用户只看到「下载失败」无从排查; 常见真因=Lark 未登录/链接失效/网络超时)。
                        self.update_task_status.emit(row_idx, _status_with_cause("❌ 执行异常", e))
                        self.update_validation.emit(row_idx, "❌ 执行中断")
                        self.failed_tasks += 1
                        self.emit_global_stats()
                        self.log_msg.emit(f"单据 {lark_id} 异常: {str(e)}")

                context.close()
                self.log_msg.emit("当前队列执行完毕。")
                self.finished_signal.emit()

        except Exception as e:
            self.log_msg.emit(f"引擎启动失败: {str(e)}")
            self.finished_signal.emit()

    def stop(self):
        self.is_running = False
        self.is_paused = False

    def pause(self):
        self.is_paused = True

    def resume(self):
        self.is_paused = False
