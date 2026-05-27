import sys
import os
import time
import subprocess
import re
import webbrowser
import csv
import shutil
import tempfile
import threading
import zipfile
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

# ==========================================
# 第一阶段：环境自举 (Bootstrapping)
# ==========================================
def install_requirements():
    print("正在进行环境自检...")
    required_packages = {
        'PyQt6': 'PyQt6',
        'playwright': 'playwright',
        'pandas': 'pandas',
        'openpyxl': 'openpyxl',
        'xlwings': 'xlwings',
        'translators': 'translators',
        'keyring': 'keyring',
    }
    
    needs_playwright_install = False

    for module_name, pip_name in required_packages.items():
        try:
            __import__(module_name)
        except ImportError:
            print(f"检测到未安装 {pip_name}，正在自动为您安装，请稍候...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", pip_name, "-i", "https://pypi.tuna.tsinghua.edu.cn/simple"])
            if pip_name == 'playwright':
                needs_playwright_install = True

    if needs_playwright_install:
        print("正在初始化 Playwright 浏览器内核 (仅首次需要，时间较长)...")
        subprocess.check_call([sys.executable, "-m", "playwright", "install", "chromium"])
        print("环境初始化完成！")

install_requirements()

import pandas as pd
from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
                             QPushButton, QTableView, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
                             QProgressBar, QLabel, QFileDialog, QMessageBox, QCheckBox,
                             QComboBox, QLineEdit, QGroupBox, QGridLayout, QSplitter,
                             QDialog, QListWidget, QListWidgetItem, QMenu, QToolButton, QFrame, QSizePolicy, QProgressDialog,
                             QDateEdit, QTabWidget, QRadioButton, QButtonGroup, QInputDialog)
from PyQt6.QtCore import QThread, pyqtSignal, Qt, QTimer, QAbstractTableModel, QModelIndex, QDate, QPoint
from PyQt6.QtGui import (
    QIcon, QAction, QKeySequence, QShortcut, QBrush, QColor, QFont,
    QStandardItemModel, QStandardItem, QUndoCommand, QUndoStack,
)
from playwright.sync_api import sync_playwright

LARK_STATUSES = ["Approved", "Recalled", "Rejected", "Under Review"]
SAVE_MODE_DIRECT = "direct"
SAVE_MODE_COST_CODE = "cost_code"
SAVE_MODE_FLAT = "flat"
LARK_BASE_EXPORT_URL = "https://z1wxnr4c1l.sg.larksuite.com/base/YqjGbwqxLabsmls8Ss3utAltsXd?table=tblnO1OxDv2LiT2W&view=vewfF0B4Lw"
LARK_BASE_ID = "YqjGbwqxLabsmls8Ss3utAltsXd"
LARK_SOURCE_SHEET_NAME = "Construction Cost Request（1）（2）"
LARK_TARGET_WORKBOOK_NAME = "Lark&Ramp.xlsm"
LARK_TARGET_SHEET_NAME = "Construction Cost Request3"
LARK_DOWNLOAD_RANGE_TABLE_NAME = "Construction Cost Request"
LARK_EXPORT_MAX_COL = 84  # A:CF
LARK_FORMULA_START_ROW = 2
SOURCE_SPEED_LARK = "speed_lark"
SOURCE_PAYMENT_LARK = "payment_lark"
SOURCE_RAMP = "ramp"
SOURCE_PROJECT = "project"
SOURCE_LABELS = {
    SOURCE_SPEED_LARK: "Speed Lark",
    SOURCE_PAYMENT_LARK: "Payment Lark",
    SOURCE_RAMP: "Ramp",
    SOURCE_PROJECT: "Project",
    "scope.dynamic_cost": "线上动态成本",
}
PAYMENT_BASE_EXPORT_URL = "https://z1wxnr4c1l.sg.larksuite.com/base/AAlkbRmAFaemZ2sfHvJly5yrgNd?table=tblDSJaV6j73rCPv&view=vewgxpkyor"
PAYMENT_BASE_ID = "AAlkbRmAFaemZ2sfHvJly5yrgNd"
PAYMENT_TARGET_SHEET_NAME = "Payment Request 2026"
PAYMENT_DOWNLOAD_RANGE_TABLE_NAME = "Payment Request 2026"
PAYMENT_EXPORT_MAX_COL = 84
RAMP_TRANSACTIONS_URL = "https://app.ramp.com/expenses/transactions/all"
RAMP_LINK_TABLE_URL = "https://z1wxnr4c1l.sg.larksuite.com/wiki/WZ20whMe5iHcU9kwSgPlGnpPgph?table=tblpTmFyNBJABTEb&view=vewwNfuk0A#CategorySuggested"
RAMP_LINK_DOWNLOAD_RANGE_TABLE_NAME = "ramp链接"
RAMP_LINK_EXPORT_SHEET_NAME = "数据表"
RAMP_TARGET_SHEET_NAME = "Ramp"
RAMP_EXPORT_MAX_COL = 57  # A:BE
RAMP_LINK_TOLERANCE_SECONDS = 300
RAMP_LINK_POLL_SECONDS = 15
RAMP_LINK_POLL_TIMEOUT_SECONDS = None
RAMP_PAGE_REFRESH_SECONDS = 60
RAMP_PAGE_RESTART_SECONDS = 120
EXCEL_WRITE_LOCK = threading.Lock()
LARK_BROWSER_PROFILE_LOCK = threading.Lock()

# Batch A feature flags (v2 integration). Set to False to fall back to the
# legacy ExcelLoadWorker + RecordTableModel path if the new pipeline misbehaves.
USE_NEW_PIPELINE = True
USE_NEW_GRID = True

DISPLAY_TYPE_MAP = {
    "speed request1": "Speed Lark",
    "speed request2": "Speed Lark",
    "speed request3": "Speed Lark",
    "payment - entity expense": "Payment - Entity Expense",
    "payment - project expense": "Payment - Project Expense",
    "payment - project expense (hard cost)": "Payment - Project Expense (Hard Cost)",
    "payment - project expense (soft cost)": "Payment - Project Expense (Soft Cost)",
    "ramp": "Ramp",
}


def is_drive_root(path):
    normalized = os.path.abspath(path)
    drive, tail = os.path.splitdrive(normalized)
    return bool(drive) and tail in (chr(92), '/')


def resolve_script_dir():
    candidates = []
    if getattr(sys, 'frozen', False):
        candidates.append(os.path.dirname(os.path.abspath(sys.executable)))
    try:
        candidates.append(os.path.dirname(os.path.abspath(__file__)))
    except Exception:
        pass
    if len(sys.argv) > 0 and sys.argv[0]:
        candidates.append(os.path.dirname(os.path.abspath(sys.argv[0])))
    try:
        candidates.append(os.getcwd())
    except Exception:
        pass

    for candidate in candidates:
        if not candidate:
            continue
        normalized = os.path.abspath(candidate)
        if is_drive_root(normalized):
            continue
        if os.path.isdir(normalized):
            return normalized
    return os.path.dirname(os.path.abspath(__file__))


def clean_text(value):
    if pd.isna(value):
        return ""
    text = str(value).strip()
    if text.lower() in {"nan", "none", "nat"}:
        return ""
    return text


def classify_display_type(category_value, status_value):
    category = clean_text(category_value)
    mapped = DISPLAY_TYPE_MAP.get(category.casefold())
    if mapped:
        return mapped
    if clean_text(status_value).casefold() == "ramp":
        return "Ramp"
    return "Speed Lark" if clean_text(status_value) in LARK_STATUSES else category


def parse_int(value):
    if isinstance(value, int):
        return value
    if isinstance(value, float) and not pd.isna(value):
        return int(value)
    match = re.search(r"\d+", clean_text(value))
    return int(match.group(0)) if match else 0


def normalize_for_search(value):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", clean_text(value).lower())


def safe_folder_name(value, fallback="Unknown"):
    name = clean_text(value) or fallback
    name = re.sub(r'[\\/:*?"<>|]+', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name or fallback


def split_multi_value(value):
    from lark_pro.filter_terms import parse_filter_terms
    return parse_filter_terms(clean_text(value))


def split_filter_terms(value):
    from lark_pro.filter_terms import parse_filter_terms
    return parse_filter_terms(clean_text(value), keep_empty=True)


def text_contains_term(value, term):
    return clean_text(term).casefold() in clean_text(value).casefold()


def tokenize_door_numbers(value):
    return [part for part in re.split(r"[^A-Za-z0-9]+", clean_text(value)) if part]


def contains_any_keyword(text, keywords):
    normalized_text = clean_text(text).lower()
    return any(keyword.lower() in normalized_text for keyword in keywords)


def fuzzy_match_score(query, value):
    normalized_query = normalize_for_search(query)
    normalized_value = normalize_for_search(value)
    if not normalized_query:
        return 1.0
    if normalized_query in normalized_value:
        return 1.0
    if not normalized_value:
        return 0.0
    return SequenceMatcher(None, normalized_query, normalized_value).ratio()


def build_task_dir(save_base_dir, task):
    """Build the per-task save folder.

    Item 15 naming rules:
        * Speed Lark   -> ``Speed Construction Cost Request-{request_no}``
        * Payment Lark -> ``Payment Request 2026-{request_no}``
        * Ramp         -> ``Ramp-{payer}-{YYYYMMDD pay_date}``
    """
    if task.get("save_mode") == SAVE_MODE_FLAT:
        return save_base_dir
    source_type = clean_text(task.get("source_type", "Lark"))
    task_id = safe_folder_name(task.get("process_id", ""), f"Unknown {source_type} ID")
    if source_type == "Ramp":
        payer = safe_folder_name(task.get("payer", "") or task.get("payee", ""), "UnknownPayer")
        date_token = ""
        process_id = clean_text(task.get("process_id", ""))
        digits = re.sub(r"\D", "", process_id)
        if len(digits) >= 8:
            date_token = digits[:8]
        if not date_token:
            date_token = safe_folder_name(process_id, "UnknownDate")
        task_dir = f"Ramp-{payer}-{date_token}"
    else:
        display_type = clean_text(task.get("display_type", "Speed Lark"))
        if display_type == "Speed Lark":
            prefix = "Speed Construction Cost Request"
        elif display_type.startswith("Payment"):
            prefix = "Payment Request 2026"
        else:
            prefix = display_type
        task_dir = f"{safe_folder_name(prefix, 'Lark')}-{task_id}"
    if task.get("save_mode") == SAVE_MODE_COST_CODE:
        cost_code = safe_folder_name(task.get("cost_code", ""), "Unknown Cost Code")
        return os.path.join(save_base_dir, cost_code, task_dir)
    return os.path.join(save_base_dir, task_dir)


def parse_amount(value):
    text = clean_text(value)
    if not text:
        return 0.0
    text = text.replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else 0.0


def parse_payment_date(value):
    digits = re.sub(r"\D", "", clean_text(value))
    if len(digits) < 8:
        return None
    try:
        return datetime.strptime(digits[:8], "%Y%m%d").date()
    except ValueError:
        return None


def parse_excel_records_from_df(df):
    records = []
    # df is read in physical order; keep this fallback aligned
    # with lark_pro.schema so Payment Lark columns do not shift.
    for row in df.itertuples(index=True, name=None):
        idx = row[0]
        values = row[1:]

        def value_at(pos):
            return values[pos] if pos < len(values) else ""

        col_a = clean_text(value_at(0))
        col_b = clean_text(value_at(1))
        col_c = clean_text(value_at(2))
        normalized_c = col_c.lower()
        if normalized_c == "ramp":
            source_type = "Ramp"
            lark_status = ""
        elif col_c in LARK_STATUSES:
            source_type = "Lark"
            lark_status = col_c
        else:
            continue

        display_type = classify_display_type(col_a, col_c)
        amount_text = clean_text(value_at(13))
        door_numbers = " | ".join(
            p for p in (clean_text(value_at(16)), clean_text(value_at(17))) if p
        )
        record = {
            "record_id": len(records),
            "excel_row": idx + 1,
            "source_type": source_type,
            "display_type": display_type,
            "lark_status": lark_status,
            "status_text": "Ramp" if source_type == "Ramp" else lark_status,
            "process_id": col_b,
            "payment_date": parse_payment_date(col_b),
            "name": clean_text(value_at(3)),
            "has_attachment": clean_text(value_at(4)),
            "link": clean_text(value_at(5)),
            "attachment_count": parse_int(value_at(6)),
            "attachment_count_text": clean_text(value_at(6)),
            "reason": clean_text(value_at(7)),
            "detail": clean_text(value_at(8)),
            "cost_code": clean_text(value_at(10)) or clean_text(value_at(9)),
            "payer": clean_text(value_at(11)),
            "payee": clean_text(value_at(12)),
            "amount": amount_text,
            "amount_value": parse_amount(amount_text),
            "door_numbers": door_numbers,
            "door_tokens": {token.lower() for token in tokenize_door_numbers(door_numbers)},
            "search_cache": "",
            "web_count_text": "等待扫描",
            "actual_count_text": "0",
            "validation_text": "等待校验",
            "progress_text": "0%",
            "task_status_text": "等待中",
        }
        searchable = [
            record["display_type"], record["source_type"], record["status_text"], record["process_id"], record["name"],
            record["door_numbers"], record["reason"], record["detail"], record["cost_code"],
            record["payer"], record["payee"], record["amount"], record["link"]
        ]
        record["search_cache"] = normalize_for_search(" ".join(searchable))
        records.append(record)
    return records


class ExcelLoadWorker(QThread):
    loaded = pyqtSignal(str, list)
    failed = pyqtSignal(str)

    def __init__(self, path):
        super().__init__()
        self.path = path

    def run(self):
        try:
            df = pd.read_excel(
                self.path,
                sheet_name="Lark&Ramp_total",
                header=None,
                usecols=list(range(23)),
                engine="openpyxl",
            )
            records = parse_excel_records_from_df(df)
            if not records:
                raise ValueError("未识别到 Lark 或 Ramp 数据，请检查 B/C/F 等列是否有内容。")
            self.loaded.emit(self.path, records)
        except Exception as e:
            self.failed.emit(str(e))


class LarkLoginRequiredError(RuntimeError):
    pass


class LarkDataRefreshWorker(QThread):
    progress = pyqtSignal(str)
    require_login_signal = pyqtSignal()
    succeeded = pyqtSignal(str, str)
    failed = pyqtSignal(str)

    MORE_BUTTON_SELECTORS = [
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
    DOWNLOAD_RANGE_DROPDOWN_SELECTORS = [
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
        self.script_dir = script_dir if script_dir and os.path.isdir(script_dir) and not is_drive_root(script_dir) else resolve_script_dir()
        self.profile_dir = os.path.join(os.path.expanduser("~"), "Documents", "Lark_Auto_Profile")
        self.download_dir = os.path.join(self.script_dir, "downloads")
        self.backup_dir = os.path.join(self.script_dir, "backups")
        self.downloaded_path = ""
        self.downloaded_paths = []
        self.defer_excel_calculation = False

    def emit_progress(self, message):
        print(message)
        self.progress.emit(message)

    def emit_stage_progress(self, stage, percent):
        self.progress.emit(f"__STAGE__|{stage}|{percent}")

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
                    self.emit_stage_progress("正在获取最新数据", 5)
                    self.emit_progress("正在后台隐藏模式更新飞书数据源...")
                    self.downloaded_paths = self.export_lark_data_with_browser(p, headless=True)
                except LarkLoginRequiredError:
                    self.emit_progress("检测到飞书登录已失效，正在打开浏览器供您登录...")
                    self.require_login_signal.emit()
                    self.downloaded_paths = self.export_lark_data_with_browser(p, headless=False)

            target_path = os.path.join(self.script_dir, LARK_TARGET_WORKBOOK_NAME)
            self.emit_stage_progress("正在整理分析数据", 60)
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
            self.emit_stage_progress("正在展示数据", 92)
            self.succeeded.emit(target_path, construction_path)
        except Exception as e:
            message = str(e)
            print(f"飞书数据源更新失败: {message}")
            self.failed.emit(message)


class SingleLarkSourceRefreshWorker(LarkDataRefreshWorker):
    """Refresh one Feishu/Lark source sheet independently."""

    succeeded = pyqtSignal(str, str, str)  # source_key, target_path, downloaded_path
    failed = pyqtSignal(str, str)          # source_key, error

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

    def run(self):
        try:
            os.makedirs(self.profile_dir, exist_ok=True)
            os.makedirs(self.download_dir, exist_ok=True)
            os.makedirs(self.backup_dir, exist_ok=True)
            with sync_playwright() as p:
                try:
                    self.emit_stage_progress("正在获取最新数据", 5)
                    self.emit_progress(f"正在后台隐藏模式更新 {self.page_label}...")
                    downloaded_path = self.export_lark_excel_with_source_browser(p, headless=True)
                except LarkLoginRequiredError:
                    self.emit_progress(f"检测到 {self.page_label} 需要飞书登录，正在打开浏览器供您登录...")
                    self.require_login_signal.emit()
                    downloaded_path = self.export_lark_excel_with_source_browser(p, headless=False)
            target_path = os.path.join(self.script_dir, LARK_TARGET_WORKBOOK_NAME)
            self.emit_stage_progress("正在写入工作簿", 70)
            self.merge_export_into_workbook(
                downloaded_path,
                target_path,
                source_sheet_name=self.source_sheet_name,
                target_sheet_name=self.target_sheet_name,
                max_col=self.max_col,
                fill_geturl=self.fill_geturl,
                allow_first_source_sheet=self.allow_first_source_sheet,
                require_data_rows=self.require_data_rows,
                calculate=not self.defer_excel_calculation,
            )
            self.emit_stage_progress("等待自动刷新展示", 95)
            self.succeeded.emit(self.source_key, target_path, downloaded_path)
        except Exception as e:
            message = str(e)
            print(f"{self.page_label} 更新失败: {message}")
            self.failed.emit(self.source_key, message)

    def export_lark_excel_with_source_browser(self, playwright, headless):
        context = None
        lock_acquired = False
        try:
            self.emit_progress("正在等待飞书浏览器 Profile 空闲...")
            lock_acquired = LARK_BROWSER_PROFILE_LOCK.acquire(timeout=600)
            if not lock_acquired:
                raise RuntimeError("等待飞书浏览器 Profile 空闲超时，请稍后重试。")
            context = playwright.chromium.launch_persistent_context(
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
    def __init__(self, script_dir):
        super().__init__(
            script_dir,
            source_key=SOURCE_SPEED_LARK,
            export_url=LARK_BASE_EXPORT_URL,
            expected_url_marker=LARK_BASE_ID,
            prefix="lark_export",
            page_label="Construction Cost Request3",
            login_message="检测到需要登录，请在弹出的浏览器中完成飞书登录，以便导出 Construction Cost Request3。",
            timeout_debug_name="login_or_bitable_timeout",
            download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME,
            source_sheet_name=LARK_SOURCE_SHEET_NAME,
            target_sheet_name=LARK_TARGET_SHEET_NAME,
            max_col=LARK_EXPORT_MAX_COL,
            fill_geturl=True,
        )


class PaymentLarkRefreshWorker(SingleLarkSourceRefreshWorker):
    def __init__(self, script_dir):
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
            select_download_range=True,
        )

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
            construction_path = self.export_lark_excel(page, interactive_login=not headless)
            self.emit_progress("Construction Cost Request3 已导出，继续导出 Payment Request 2026...")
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
            context = playwright.chromium.launch_persistent_context(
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
            'text="登录"', 'text="扫码登录"', 'text="继续使用飞书"', 'text="Continue with Lark"',
            "input[placeholder*='手机号']", "input[placeholder*='Phone']", "input[type='password']"
        ]
        for selector in login_indicators:
            try:
                if page.locator(selector).first.is_visible(timeout=500):
                    return True
            except Exception:
                continue
        return False

    def wait_for_bitable_ready(self, page, timeout=300, interactive_login=True, expected_url_marker=LARK_BASE_ID):
        deadline = time.time() + timeout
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
            try:
                page.wait_for_load_state("domcontentloaded", timeout=3000)
            except Exception:
                pass
            if self.is_login_page(page):
                if not interactive_login:
                    raise LarkLoginRequiredError("飞书需要重新登录。")
                time.sleep(1)
                continue
            for selector in ready_selectors:
                try:
                    if page.locator(selector).first.is_visible(timeout=800):
                        return True
                except Exception:
                    continue
            if expected_url_marker and expected_url_marker in page.url:
                return True
            time.sleep(1)
        return False

    def wait_for_first_visible(self, page, selectors, timeout=10000):
        deadline = time.time() + timeout / 1000
        last_error = None
        while time.time() < deadline:
            for selector in selectors:
                try:
                    locator = page.locator(selector).first
                    locator.wait_for(state="visible", timeout=800)
                    return locator
                except Exception as e:
                    last_error = e
            time.sleep(0.2)
        raise RuntimeError(f"等待页面元素超时: {selectors[0]} ({last_error})")

    def click_first_visible(self, page, selectors, timeout=10000, description="页面元素"):
        deadline = time.time() + timeout / 1000
        last_error = None
        while time.time() < deadline:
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
            time.sleep(0.2)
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
    ):
        self.emit_stage_progress("正在获取最新数据", 10)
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
            raise RuntimeError(f"等待{page_label}登录或多维表格加载超时，请确认账号权限和网络状态。")

        self.emit_progress("飞书页面已就绪，准备打开导出菜单...")
        self.emit_stage_progress("正在获取最新数据", 25)
        self.open_export_menu(page)
        self.configure_download_modal(
            page,
            download_range_table_name=download_range_table_name,
            select_download_range=select_download_range,
        )
        return self.download_export_file(page, prefix=prefix)

    def open_export_menu(self, page):
        export_item = self.open_more_menu_and_find_export_item(page)
        if export_item is None:
            self.click_first_visible(page, self.EXCEL_CSV_SELECTORS, timeout=10000, description="Excel/CSV 文件")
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
                        self.wait_for_first_visible(page, ['text="下载设置"', 'text="Download settings"', "div[role='dialog']"], timeout=1500)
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
            raise RuntimeError("已找到“导出”菜单，但未能展开 Excel/CSV 子菜单，可能是飞书页面结构变化。")

        self.click_first_visible(page, self.EXCEL_CSV_SELECTORS, timeout=10000, description="Excel/CSV 文件")

    def open_more_menu_and_find_export_item(self, page):
        try:
            return self.wait_for_first_visible(page, self.EXPORT_ITEM_SELECTORS, timeout=1500)
        except Exception:
            pass

        more_candidates = self.collect_visible_more_candidates(page)
        if not more_candidates:
            self.capture_debug(page, "more_button_missing")
            raise RuntimeError("未找到可点击的“更多/三点”按钮，可能是飞书页面结构变化或账号无权限。")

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
                    self.emit_progress(f"已尝试点击更多按钮候选: {selector} #{index + 1}（第 {attempt} 次）")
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
                        return self.wait_for_first_visible(page, self.EXPORT_ITEM_SELECTORS, timeout=6000)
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
    ):
        try:
            self.wait_for_first_visible(
                page,
                ['text="下载设置"', 'text="Download settings"', "div[role='dialog']"],
                timeout=15000,
            )
        except Exception:
            self.capture_debug(page, "download_modal_missing")
            raise RuntimeError("未检测到“下载设置”弹窗。")

        for selector in ["label:has-text('Excel')", "div[role='radio']:has-text('Excel')", 'text="Excel"']:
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

        self.select_current_table_all_data_range(page, download_range_table_name=download_range_table_name)

    def select_current_table_all_data_range(self, page, download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME):
        self.emit_progress("正在选择下载的数据范围...")
        if not self.open_download_range_dropdown(page, download_range_table_name=download_range_table_name):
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

        if self.click_option_by_subtitle(page, ["当前数据表的全部数据", "All data in current table"]):
            self.emit_progress("已通过文本回溯选择当前数据表的全部数据。")
            return

        self.capture_debug(page, "download_range_option_missing")
        raise RuntimeError("已打开“下载的数据范围”下拉框，但未找到“当前数据表的全部数据”选项。")

    def open_download_range_dropdown(self, page, download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME):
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
                    if download_range_table_name and download_range_table_name not in text:
                        continue
                    locator.scroll_into_view_if_needed(timeout=3000)
                    locator.click(timeout=5000)
                    self.emit_progress("已打开下载的数据范围下拉框。")
                    return True
                except Exception:
                    continue

        return self.click_range_dropdown_by_label(page, download_range_table_name=download_range_table_name)

    def click_range_dropdown_by_label(self, page, download_range_table_name=LARK_DOWNLOAD_RANGE_TABLE_NAME):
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
                if (visible(sibling) && optionKeys.some((key) => siblingText.includes(key))) {
                    return clickElement(sibling);
                }
                const child = Array.from(sibling.querySelectorAll('div, button, [role="combobox"], [class*="select"], [class*="dropdown"]'))
                    .find((el) => visible(el) && optionKeys.some((key) => (el.innerText || '').includes(key)));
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
            clicked = page.evaluate(script, [download_range_table_name] if download_range_table_name else [])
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
        const text = (node.nodeValue || '').trim();
        if (!subtitles.some((subtitle) => text.includes(subtitle))) continue;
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

    def download_export_file(self, page, prefix="lark_export"):
        self.emit_progress("正在触发飞书导出下载...")
        try:
            with page.expect_download(timeout=90000) as download_info:
                self.click_first_visible(page, self.DOWNLOAD_BUTTON_SELECTORS, timeout=10000, description="下载按钮")
            download = download_info.value
        except Exception:
            self.capture_debug(page, "download_event_missing")
            raise RuntimeError("点击下载后未捕获到文件下载事件，请确认导出权限或重试。")

        suggested_name = self.safe_filename(download.suggested_filename or f"{prefix}.xlsx")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        save_path = os.path.join(self.download_dir, f"{prefix}_{timestamp}_{suggested_name}")
        download.save_as(save_path)
        save_path = self.normalize_downloaded_workbook(save_path, prefix=prefix)
        self.emit_stage_progress("正在获取最新数据", 55)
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
                self.emit_progress(f"飞书导出扩展名为 Excel，但内容是 CSV，已按 CSV 处理: {new_path}")
                return new_path
            raise RuntimeError(f"飞书导出文件无法作为 Excel 打开: {e}")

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

    def find_last_source_row(self, source_path, source_sheet_name=LARK_SOURCE_SHEET_NAME, max_col=LARK_EXPORT_MAX_COL, allow_first_source_sheet=False):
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
            resolved_sheet_name = self.resolve_workbook_sheet_name(wb, source_sheet_name, allow_first_source_sheet)
            ws = wb[resolved_sheet_name]
            if hasattr(ws, "reset_dimensions"):
                ws.reset_dimensions()
            last_row = 0
            for row_num, row in enumerate(ws.iter_rows(min_row=1, max_col=max_col, values_only=True), start=1):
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
                with open(csv_path, "r", newline="", encoding=encoding) as f:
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

        last_row = self.find_last_source_row(source_path, source_sheet_name, max_col, allow_first_source_sheet)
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
                raise RuntimeError("目标工作簿当前为只读状态，可能已在 Excel 中打开或被云盘同步锁定。请关闭该工作簿后重试。")

            target_sheet = target_wb.sheets[target_sheet_name]
            used_last_row = max(target_sheet.used_range.last_cell.row, last_row)

            self.emit_stage_progress("正在整理分析数据", 68)
            self.emit_progress(f"正在覆盖 {target_sheet_name} 前 {max_col} 列，共 {last_row} 行...")
            target_sheet.range((1, 1), (used_last_row, max_col)).clear_contents()
            if os.path.splitext(local_source_path)[1].lower() == ".csv":
                rows = self.read_csv_rows(local_source_path, max_col)
                target_sheet.range((1, 1), (len(rows), max_col)).value = rows
            else:
                source_wb = app.books.open(local_source_path, update_links=False, read_only=True)
                source_sheet = self.xlwings_sheet(source_wb, source_sheet_name, allow_first_source_sheet)
                source_sheet.range((1, 1), (last_row, max_col)).api.Copy(
                    Destination=target_sheet.range("A1").api
                )
                try:
                    app.api.CutCopyMode = False
                except Exception:
                    pass

            if fill_geturl:
                self.fill_missing_geturl_formulas(target_sheet, last_row)
            self.emit_stage_progress("正在整理分析数据", 82)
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
            raise RuntimeError(f"写入或计算 Lark&Ramp.xlsm 失败，已保留备份 {backup_path}。错误: {e}")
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
            raise RuntimeError(f"Excel 原地保存失败，请确认 Lark&Ramp.xlsm 未被打开且云盘同步已完成: {e}")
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

    def __init__(self, script_dir):
        super().__init__(script_dir)
        self.profile_dir = os.path.join(self.script_dir, "chrome_profile", "ramp_manual")
        # Reuse the normal Lark browser profile so the Ramp-link sheet can use
        # the same logged-in Feishu/Lark session instead of asking again.
        self.lark_link_profile_dir = os.path.join(os.path.expanduser("~"), "Documents", "Lark_Auto_Profile")
        self.downloaded_zip_path = ""
        self.extracted_csv_path = ""
        self.link_export_paths = []
        self.ramp_context = None
        self.ramp_page = None
        self.lark_link_context = None
        self.lark_link_page = None
        self.manual_download_link_sent = threading.Event()
        self.lark_link_profile_lock_acquired = False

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
            return playwright.chromium.launch_persistent_context(channel="chrome", **options)
        except Exception as e:
            raise RuntimeError(f"启动系统 Chrome 失败。请确认已安装 Google Chrome，或关闭残留的 Ramp 专用 Chrome 窗口后重试: {e}")

    def get_ramp_browser_page(self, playwright, viewport=None):
        if self.ramp_context:
            try:
                if self.ramp_page and not self.ramp_page.is_closed():
                    return self.ramp_context, self.ramp_page
                self.ramp_page = self.ramp_context.pages[0] if self.ramp_context.pages else self.ramp_context.new_page()
                return self.ramp_context, self.ramp_page
            except Exception:
                self.ramp_context = None
                self.ramp_page = None
        self.ramp_context = self.launch_ramp_browser_context(playwright, viewport=viewport)
        self.configure_ramp_browser_context(self.ramp_context)
        self.ramp_page = self.ramp_context.pages[0] if self.ramp_context.pages else self.ramp_context.new_page()
        return self.ramp_context, self.ramp_page

    def run(self):
        try:
            os.makedirs(self.profile_dir, exist_ok=True)
            os.makedirs(self.lark_link_profile_dir, exist_ok=True)
            os.makedirs(self.download_dir, exist_ok=True)
            os.makedirs(self.backup_dir, exist_ok=True)

            with sync_playwright() as p:
                self.emit_stage_progress("正在触发 Ramp 导出", 5)
                trigger_time = self.trigger_ramp_export(p)
                self.emit_stage_progress("正在等待邮件链接", 35)
                download_link = self.poll_ramp_download_link(p, trigger_time)
                self.emit_stage_progress("正在下载 Ramp 文件", 58)
                self.downloaded_zip_path = self.download_ramp_file(p, download_link)

            self.emit_stage_progress("正在解析 Ramp 文件", 70)
            self.extracted_csv_path = self.normalize_ramp_export_to_csv(self.downloaded_zip_path)
            target_path = os.path.join(self.script_dir, LARK_TARGET_WORKBOOK_NAME)
            self.emit_stage_progress("正在写入 Ramp 数据", 80)
            self.merge_csv_into_workbook(
                self.extracted_csv_path,
                target_path,
                calculate=not self.defer_excel_calculation,
            )
            self.cleanup_success_files()
            self.emit_stage_progress("Ramp 数据更新完成", 100)
            self.succeeded.emit(target_path, self.extracted_csv_path)
        except Exception as e:
            message = str(e)
            print(f"Ramp 数据源更新失败: {message}")
            self.failed.emit(message)
        finally:
            self.cleanup_link_exports()
            self.close_lark_link_context()

    def trigger_ramp_export(self, playwright):
        self.emit_progress("正在用你的默认浏览器打开 Ramp 页面，请自行登录并手动点击导出/下载链接。")
        try:
            webbrowser.open(RAMP_TRANSACTIONS_URL)
        except Exception as e:
            raise RuntimeError(f"无法用默认浏览器打开 Ramp 页面: {e}")
        self.require_action_signal.emit(
            "已使用你的默认浏览器打开 Ramp 页面。\n\n请在你平时使用的浏览器中自行登录 Ramp，并手动点击导出/下载链接。"
            "\n完成后请回到程序点击“已手动发送下载链接，程序继续操作”。"
        )
        while not self.manual_download_link_sent.wait(0.5):
            pass
        trigger_time = datetime.now(timezone.utc)
        self.emit_progress("已开始等待飞书 Ramp 链接表出现本次下载链接。")
        return trigger_time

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
            if self.is_blank_page(page):
                last_restart = time.time()
                last_reload = last_restart
                wait_started = last_restart
                self.restart_ramp_page(page, "检测到 Ramp 浏览器为空白页，正在立即重新打开页面...")
                time.sleep(2)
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
                    self.require_action_signal.emit("检测到 Ramp 登录页。请在弹出的浏览器中手动完成登录、SSO 或 MFA，程序会自动继续。")
                time.sleep(2)
                continue
            elif "app.ramp.com" in url and not action_prompted:
                self.emit_progress("Ramp 页面仍在加载，等待登录表单或交易列表出现...")

            if self.detect_ramp_manual_challenge(page) and not action_prompted:
                wait_started = time.time()
                last_reload = wait_started
                last_restart = wait_started
                action_prompted = True
                self.require_action_signal.emit("Ramp 需要 MFA、验证码、SSO 或设备验证。请在弹出的浏览器中手动完成验证，程序会自动继续。")
                time.sleep(2)
                continue

            if time.time() - wait_started >= RAMP_PAGE_RESTART_SECONDS and time.time() - last_restart >= RAMP_PAGE_RESTART_SECONDS:
                last_restart = time.time()
                last_reload = last_restart
                wait_started = last_restart
                self.restart_ramp_page(page, "Ramp 页面超过 2 分钟没有进入可操作状态，正在重新打开页面...")
            elif time.time() - last_reload >= RAMP_PAGE_REFRESH_SECONDS:
                last_reload = time.time()
                self.reload_ramp_page(page, "Ramp 页面超过 1 分钟没有进入可操作状态，正在刷新页面...")

            time.sleep(2)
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
                    current_page.goto(RAMP_TRANSACTIONS_URL, wait_until="domcontentloaded", timeout=15000)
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
        return self.press_windows_key_sequence([
            ("down", 0x11),
            ("tap", 0x56),
            ("up", 0x11),
        ])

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
                inp = INPUT(type=INPUT_KEYBOARD, union=INPUT_UNION(ki=KEYBDINPUT(vk, 0, flags, 0, 0)))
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
                inp = INPUT(type=INPUT_KEYBOARD, union=INPUT_UNION(ki=KEYBDINPUT(vk, 0, flags, 0, 0)))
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
            label = page.get_by_text(re.compile(r"Trust this device|Remember this device", re.I)).first
            if label.is_visible(timeout=800):
                container = label.locator("xpath=ancestor::*[self::label or self::div or self::section or self::button][1]")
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
                            page.mouse.click(max(0, box["x"] + x_offset), box["y"] + box["height"] / 2)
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
            trust_text = page.get_by_text(re.compile(r"^\s*(Trust this device|Remember this device)\??\s*$", re.I)).first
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
            return bool(page.evaluate("""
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
"""))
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
                button = page.get_by_role("button", name=re.compile(rf"^{re.escape(label)}$", re.I)).first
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
            box = page.get_by_text(re.compile(r"Trust this device|Remember this device", re.I)).first.bounding_box(timeout=1000)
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
                self.click_first_visible(page, self.RAMP_EXPORT_BUTTON_SELECTORS, timeout=5000, description="Ramp Export 按钮")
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
                self.click_first_visible(page, self.RAMP_EXPORT_BUTTON_SELECTORS, timeout=5000, description="Ramp Export 按钮")
                break
            except Exception as e:
                last_error = e
                self.emit_progress("Ramp Export 按钮尚未出现，继续等待页面加载...")
                time.sleep(3)
        else:
            self.capture_debug(page, "ramp_export_button_missing")
            raise RuntimeError(f"点击 Ramp Export 按钮失败，页面可能尚未加载完成或账号无导出权限。最后错误: {last_error}")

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
                label = clean_text(candidate.get_attribute("aria-label") or candidate.get_attribute("title") or candidate.inner_text(timeout=300))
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
                label = clean_text(candidate.get_attribute("aria-label") or candidate.get_attribute("title") or candidate.inner_text(timeout=300))
                if re.search(r"export|download", label, re.I):
                    candidate.click(timeout=5000)
                    self.emit_progress("已点击 Ramp Export/Download 图标按钮。")
                    return True
                candidate.hover(timeout=1500)
                time.sleep(0.35)
                tooltip = page.get_by_role("tooltip").filter(has_text=re.compile(r"Export|Download", re.I)).first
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
        deadline = None if RAMP_LINK_POLL_TIMEOUT_SECONDS is None else time.time() + RAMP_LINK_POLL_TIMEOUT_SECONDS
        last_error = None
        while deadline is None or time.time() < deadline:
            try:
                link = self.copy_latest_ramp_download_link(playwright, trigger_time)
                if link:
                    self.emit_progress("已从飞书 Ramp 链接表最上面一行读取到本次导出链接。")
                    return link
                self.emit_progress("飞书 Ramp 链接表最上面一行尚未出现本次导出链接，继续等待...")
            except LarkLoginRequiredError as e:
                self.require_action_signal.emit("飞书 Ramp 链接表需要登录。请在弹出的浏览器中完成登录。")
                last_error = e
            except Exception as e:
                last_error = e
                self.emit_progress(f"读取 Ramp 链接表失败，稍后重试: {e}")
            time.sleep(RAMP_LINK_POLL_SECONDS)
        raise RuntimeError(f"在 {RAMP_LINK_POLL_TIMEOUT_SECONDS} 秒内未获取到 Ramp 下载链接。最后错误: {last_error}")

    def get_lark_link_page(self, playwright, accept_downloads=False):
        if self.lark_link_context:
            try:
                page = self.lark_link_page
                if page is None or page.is_closed():
                    page = self.lark_link_context.pages[0] if self.lark_link_context.pages else self.lark_link_context.new_page()
                    self.lark_link_page = page
                return self.lark_link_context, page
            except Exception:
                self.close_lark_link_context()
        os.makedirs(self.lark_link_profile_dir, exist_ok=True)
        try:
            self.emit_progress("正在等待飞书链接表浏览器 Profile 空闲...")
            self.lark_link_profile_lock_acquired = LARK_BROWSER_PROFILE_LOCK.acquire(timeout=600)
            if not self.lark_link_profile_lock_acquired:
                raise RuntimeError("等待飞书浏览器 Profile 空闲超时，请稍后重试。")
            self.lark_link_context = playwright.chromium.launch_persistent_context(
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
                "无法打开飞书 Ramp 链接表浏览器。请确认 Lark 自动更新窗口已关闭后重试。"
                f" 原因: {e}"
            )
        try:
            self.lark_link_context.grant_permissions(
                ["clipboard-read", "clipboard-write"],
                origin="https://z1wxnr4c1l.sg.larksuite.com",
            )
        except Exception:
            pass
        self.lark_link_page = self.lark_link_context.pages[0] if self.lark_link_context.pages else self.lark_link_context.new_page()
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
            self.require_action_signal.emit("请在弹出的浏览器中完成飞书登录，以便复制 Ramp 邮件链接表。")
        if not self.wait_for_lark_export_page_ready(page, timeout=180, require_export_controls=False):
            return ""
        # Give the Feishu grid enough time to render rows before reading cells.
        time.sleep(3)
        link_text = self.copy_lark_table_cell_text(page, [(300, 160), (320, 160), (340, 160), (360, 160), (300, 168)])
        link = self.extract_first_url(link_text)
        if not link:
            return ""
        date_text = self.copy_lark_table_cell_text(page, [(515, 160), (530, 160), (560, 160), (515, 168), (530, 168)])
        sent_at = self.parse_ramp_link_time(date_text)
        if sent_at:
            diff = (sent_at - trigger_time).total_seconds()
            if -60 <= diff <= RAMP_LINK_TOLERANCE_SECONDS:
                return link
            self.emit_progress("已复制到 Ramp 链接表第一行，但时间不属于本次导出，继续等待...")
            return ""
        self.emit_progress("已复制到 Ramp 链接表第一行链接但未读到时间；按用户刚刚确认的下载链接直接处理。")
        return link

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
                    text = clean_text(page.evaluate("() => navigator.clipboard ? navigator.clipboard.readText() : ''"))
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
            raise RuntimeError("未检测到飞书 Ramp 链接表下载设置弹窗。")

        for selector in ["label:has-text('Excel')", "div[role='radio']:has-text('Excel')", 'text="Excel"']:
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
                self.click_first_visible(page, self.DOWNLOAD_BUTTON_SELECTORS, timeout=10000, description="下载按钮")
            download = download_info.value
        except Exception:
            self.capture_debug(page, "ramp_link_download_missing")
            raise RuntimeError("飞书 Ramp 链接表导出未捕获到下载事件。")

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
        candidates = []
        for row in df.itertuples(index=False, name=None):
            link = clean_text(row[0] if len(row) > 0 else "")
            if not self.is_download_url(link):
                continue
            sent_at = self.parse_ramp_link_time(row[1] if len(row) > 1 else "")
            if not sent_at:
                continue
            diff = (sent_at - trigger_time).total_seconds()
            if -60 <= diff <= RAMP_LINK_TOLERANCE_SECONDS:
                candidates.append((sent_at, link))
        if not candidates:
            return ""
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    def is_download_url(self, value):
        return bool(re.match(r"^https?://", clean_text(value), re.I))

    def parse_ramp_link_time(self, value):
        text = clean_text(value)
        if not text:
            return None
        if isinstance(value, datetime):
            dt = value
        else:
            match = re.search(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?", text)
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
        return dt.astimezone(timezone.utc)

    def download_ramp_file(self, playwright, url):
        self.emit_progress("正在后台下载 Ramp 链接表中的文件，不再打开 Ramp 自动化浏览器...")
        parsed = urllib.parse.urlparse(url)
        guessed_name = os.path.basename(parsed.path) or "ramp_export"
        suggested_name = self.safe_filename(guessed_name)
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        save_path = os.path.join(self.download_dir, f'ramp_export_{timestamp}_{suggested_name}')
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
            cd_name = self.filename_from_content_disposition(response.headers.get("Content-Disposition", ""))
            content_type = response.headers.get("Content-Type", "")
            if cd_name:
                save_path = os.path.join(self.download_dir, f"ramp_export_{timestamp}_{self.safe_filename(cd_name)}")
            elif "." not in os.path.basename(save_path):
                save_path = f"{save_path}{self.guess_ramp_export_extension(content_type)}"
            with open(save_path, "wb") as f:
                shutil.copyfileobj(response, f)
        save_path = self.validate_ramp_export_file(save_path)
        self.emit_progress(f'Ramp 文件已保存: {save_path}')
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
            'button:has-text(\'Download\')',
            'a:has-text(\'Download\')',
            '[role=\'button\']:has-text(\'Download\')',
            'a[download]',
            'text=/Download/i',
            'text=/下载/',
        ]
        while deadline is None or time.time() < deadline:
            url = page.url.lower()
            if any(marker in url for marker in ['/sign-in', '/login', 'auth', 'sso']):
                if not action_prompted:
                    action_prompted = True
                    self.require_action_signal.emit('Ramp 下载链接要求登录。请在弹出的浏览器中手动完成登录、SSO 或 MFA，程序会自动继续等待下载。')
                time.sleep(2)
                continue

            if self.detect_ramp_manual_challenge(page) and not action_prompted:
                action_prompted = True
                self.require_action_signal.emit('Ramp 下载链接需要 MFA、验证码或设备验证。请在弹出的浏览器中手动完成验证，程序会自动继续等待下载。')

            try:
                with page.expect_download(timeout=6000) as download_info:
                    self.click_first_visible(page, download_selectors, timeout=5000, description='Ramp 下载链接')
                return download_info.value
            except Exception as e:
                last_error = e

            self.emit_progress('Ramp 下载页面尚未触发下载，继续等待当前页面，不再重复打开下载链接。')
            time.sleep(2)

        self.capture_debug(page, 'ramp_zip_download_missing')
        raise RuntimeError(f'打开 Ramp 下载链接后未捕获到 ZIP 下载。最后错误: {last_error}')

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
                with open(csv_path, "r", newline="", encoding=encoding) as f:
                    rows = [row[:RAMP_EXPORT_MAX_COL] for row in csv.reader(f)]
                rows = [row + [""] * (RAMP_EXPORT_MAX_COL - len(row)) for row in rows if any(clean_text(cell) for cell in row)]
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
                raise RuntimeError("目标工作簿当前为只读状态，可能已在 Excel 中打开或被云盘同步锁定。请关闭该工作簿后重试。")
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
            raise RuntimeError(f"写入 Ramp 数据失败，已保留备份 {backup_path}。错误: {e}")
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


# ==========================================
# 第二阶段：后台下载引擎 (Playwright 守护线程)
# ==========================================
class DownloadWorker(QThread):
    update_task_status = pyqtSignal(int, str)         
    update_file_count = pyqtSignal(int, int)          # 网页识别数量
    update_actual_count = pyqtSignal(int, int)        # 新增：实际成功下载的数量
    update_validation = pyqtSignal(int, str)          # 新增：数量校验状态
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
        self.ramp_profile_dir = os.path.join(resolve_script_dir(), "chrome_profile", "ramp_manual")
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
            "text=登录", "text=扫码登录", "text=继续使用飞书", "text=Continue with Lark",
            "input[placeholder*='手机号']", "input[placeholder*='Phone']", "input[type='password']"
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
            if not self.is_running: return False
            try: page.wait_for_load_state("domcontentloaded", timeout=2000)
            except Exception: pass
            if not self.is_login_page(page): return True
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
        remaining_tasks = max(total_tasks - self.completed_tasks - self.failed_tasks - self.skipped_tasks, 0)
        elapsed = time.time() - self.start_time if self.start_time else 0
        self.update_global_stats.emit(self.total_success, self.completed_tasks, self.failed_tasks, self.skipped_tasks, remaining_tasks, elapsed)

    def get_task_dir(self, task):
        return build_task_dir(self.save_base_dir, task)

    def is_task_already_downloaded(self, task, expected_count=0):
        target_dir = self.get_task_dir(task)
        if not os.path.isdir(target_dir): return False
        existing_count = self.count_existing_files(target_dir)
        if existing_count == 0: return False
        if expected_count <= 0: return False
        return existing_count >= expected_count

    def count_existing_files(self, target_dir):
        if not os.path.isdir(target_dir): return 0
        return sum(1 for name in os.listdir(target_dir) if os.path.isfile(os.path.join(target_dir, name)))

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
        if os.path.exists(save_path): return original_filename, False
        download.save_as(save_path)
        return original_filename, True

    def scan_targets_until_stable(self, page, rounds=3, pause=1.5):
        best_targets = []
        stable_rounds = 0
        previous_count = -1
        for _ in range(12):
            if not self.is_running: break
            current_targets = self.collect_download_targets(page)
            current_count = len(current_targets)
            if current_count > len(best_targets): best_targets = current_targets
            if current_count == previous_count: stable_rounds += 1
            else: stable_rounds = 0
            if stable_rounds >= rounds: break
            previous_count = current_count
            time.sleep(pause)
        return best_targets

    def wait_for_document_ready(self, page, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.is_running: return False
            try: page.wait_for_load_state("domcontentloaded", timeout=3000)
            except Exception: pass
            if self.is_login_page(page): return False
            targets = self.collect_download_targets(page)
            if targets: return True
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
        try: return page.evaluate(scan_script)
        except Exception: return []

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
                if not clicked: raise RuntimeError(f"未能在页面中重新定位下载入口: {target_text}")
            download = download_info.value
        except Exception:
            new_page = None
            try:
                with context.expect_page(timeout=8000) as page_info:
                    clicked = self.click_target_via_dom(page, target_key)
                    if not clicked: raise RuntimeError(f"未能在页面中重新定位下载入口: {target_text}")
                new_page = page_info.value
                new_page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                new_page = None

            if new_page is None: raise RuntimeError("点击后既没有直接下载，也没有打开可处理的新页面")

            preview_targets = self.collect_download_targets(new_page)
            if not preview_targets: raise RuntimeError("预览页已打开，但未找到下载文本入口")

            preview_target = preview_targets[0]
            with new_page.expect_download(timeout=20000) as download_info:
                clicked = self.click_target_via_dom(new_page, preview_target.get("key"))
                if not clicked: raise RuntimeError("预览页已打开，但点击下载入口失败")
            download = download_info.value

        original_filename, is_saved = self.safe_save_download(download, target_dir)
        return original_filename, is_saved

    def launch_ramp_download_context(self, playwright, headless):
        return playwright.chromium.launch_persistent_context(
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
                        targets.append({"index": index, "selector": selector, "key": f"{selector}|{index}", "text": "Download receipt"})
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
                    filename, is_saved = self.trigger_ramp_receipt_download(page, target, target_dir)
                    if is_saved:
                        downloaded_in_task += 1
                        self.total_success += 1
                        self.log_msg.emit(f"Ramp 单据 {ramp_id} 下载成功: {filename}")
                    else:
                        skipped_same_name += 1
                        self.log_msg.emit(f"Ramp 单据 {ramp_id} 跳过同名文件: {filename}")
                    current_actual = downloaded_in_task + skipped_same_name
                    self.update_actual_count.emit(row_idx, current_actual)
                    self.update_task_progress.emit(row_idx, current_actual, max(target_download_count, current_actual))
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
                self.update_task_status.emit(row_idx, f"❌ 数量不符(需{target_download_count}实{final_actual})")
                self.update_validation.emit(row_idx, "❌ 缺失漏下")
            else:
                self.completed_tasks += 1
                self.update_validation.emit(row_idx, "✅ 一致")
                suffix = f" 含失败{failed_in_task}" if failed_in_task else ""
                self.update_task_status.emit(row_idx, f"✅ Ramp 下载完成 成功{downloaded_in_task} 跳过{skipped_same_name}{suffix}")
            self.emit_global_stats()
        except Exception as e:
            self.update_task_status.emit(row_idx, "❌ Ramp 执行异常")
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
                context = p.chromium.launch_persistent_context(
                    user_data_dir=self.profile_dir,
                    headless=not self.show_browser,
                    accept_downloads=True,
                    viewport={"width": 1280, "height": 800}
                )
                page = context.pages[0] if context.pages else context.new_page()

                for task in self.task_data:
                    if not self.is_running: break
                    if not self.wait_if_paused(): break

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
                                context = p.chromium.launch_persistent_context(self.profile_dir, headless=False, viewport={"width": 1280, "height": 800})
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
                                context = p.chromium.launch_persistent_context(self.profile_dir, headless=True, accept_downloads=True, viewport={"width": 1280, "height": 800})
                                page = context.pages[0] if context.pages else context.new_page()
                                
                            page.goto(url, wait_until="domcontentloaded")
                            time.sleep(2)

                        target_dir = self.get_task_dir(task)
                        os.makedirs(target_dir, exist_ok=True)

                        self.wait_for_document_ready(page)
                        download_targets = self.scan_targets_until_stable(page)
                        file_count_web = len(download_targets) # 网页上实际扫到的数量
                        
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
                            self.update_task_status.emit(row_idx, f"✅ 已存在，增量跳过")
                            self.update_validation.emit(row_idx, "✅ 一致(跳过)")
                            self.update_task_progress.emit(row_idx, existing_files, target_download_count)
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
                            if not self.wait_if_paused(): break
                            current_targets = self.scan_targets_until_stable(page, rounds=1, pause=1)

                            available_targets = []
                            for target in current_targets:
                                key = target.get("key")
                                if not key or key in processed_keys or retry_counts.get(key, 0) >= max_retry_per_target:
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
                                filename, is_saved = self.trigger_download(context, page, target, target_dir)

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
                                self.update_task_progress.emit(row_idx, current_actual, display_total)
                                self.emit_global_stats()

                                time.sleep(1.5)

                            except Exception as download_error:
                                retry_counts[target_key] = retry_counts.get(target_key, 0) + 1
                                self.log_msg.emit(f"单据 {lark_id} 点击“{target_text}”失败，第{retry_counts[target_key]}次: {str(download_error)}")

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
                                self.update_task_status.emit(row_idx, f"✅ 完成(含失败记录) 成功{downloaded_in_task} 跳过{skipped_same_name}")
                            else:
                                self.update_task_status.emit(row_idx, f"✅ 下载完成 成功{downloaded_in_task} 跳过{skipped_same_name}")

                        self.emit_global_stats()

                    except Exception as e:
                        self.update_task_status.emit(row_idx, f"❌ 执行异常")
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


# ==========================================
# 第三阶段：桌面交互界面 (PyQt6)
# ==========================================
class LegacyMainWindow(QMainWindow):
    COL_TYPE = 0
    COL_STATUS = 1
    COL_ID = 2
    COL_NAME = 3
    COL_DOOR = 4
    COL_REASON = 5
    COL_DETAIL = 6
    COL_COST = 7
    COL_PAYEE = 8
    COL_AMOUNT = 9
    COL_ATTACHMENT = 10
    COL_WEB_COUNT = 11
    COL_ACTUAL_COUNT = 12
    COL_VALIDATION = 13
    COL_PROGRESS = 14
    COL_TASK_STATUS = 15
    COL_OPEN_LINK = 16
    COL_OPEN_FOLDER = 17

    FILTER_FIELDS = {
        "B 编号/支付时间": "process_id",
        "C 类型/状态": "status_text",
        "D 项目/费用名称": "name",
        "E 是否有附件": "has_attachment",
        "F 链接": "link",
        "G 附件数量": "attachment_count_text",
        "H 支付原因": "reason",
        "I 支付明细": "detail",
        "J 成本代码": "cost_code",
        "K 收款人": "payee",
        "L 金额": "amount",
        "O 门牌号": "door_numbers",
    }

    def __init__(self):
        super().__init__()
        self.setWindowTitle("工程造价 Lark/Ramp 数据中心")
        self.resize(1500, 760)
        self.save_dir = ""
        self.excel_path = ""
        self.all_records = []
        self.filtered_records = []
        self.task_list = []
        self.active_tasks_by_row = {}
        self.failed_task_list = []
        self.worker = None
        self.search_matches = []
        self.search_match_index = -1
        self.auto_retries_current = 0
        self.MAX_AUTO_RETRIES = 2
        self.initUI()

    def initUI(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)

        top_layout = QHBoxLayout()
        self.btn_auto_excel = QPushButton("自动读取 Lark&Ramp.xlsm")
        self.btn_select_excel = QPushButton("选择 Excel 文件")
        self.btn_select_dir = QPushButton("选择保存主目录")
        self.cmb_save_mode = QComboBox()
        self.cmb_save_mode.addItem("按Lark流程归类保存", SAVE_MODE_DIRECT)
        self.cmb_save_mode.addItem("按成本代码归类后再按Lark流程归类保存", SAVE_MODE_COST_CODE)
        self.btn_retry_failed = QPushButton("手动重试失败任务")
        self.btn_retry_failed.setEnabled(False)
        self.chk_show_browser = QCheckBox("显示下载浏览器窗口")
        self.btn_start = QPushButton("开始下载筛选出的附件")
        self.btn_start.setEnabled(False)

        self.btn_auto_excel.clicked.connect(self.load_default_excel)
        self.btn_select_excel.clicked.connect(self.select_excel_file)
        self.btn_select_dir.clicked.connect(self.select_directory)
        self.btn_retry_failed.clicked.connect(self.retry_failed_tasks)
        self.btn_start.clicked.connect(self.start_download_initial)
        self.cmb_save_mode.currentIndexChanged.connect(self.render_table)

        self.lbl_excel_status = QLabel("尚未导入 Excel")
        self.lbl_dir_status = QLabel("尚未选择保存路径")
        self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
        self.lbl_dir_status.setStyleSheet("color: #d93025; font-weight: bold;")

        for widget in [self.btn_auto_excel, self.btn_select_excel, self.btn_select_dir, self.cmb_save_mode,
                       self.btn_retry_failed, self.chk_show_browser, self.lbl_excel_status, self.lbl_dir_status]:
            top_layout.addWidget(widget)
        top_layout.addStretch()
        top_layout.addWidget(self.btn_start)
        main_layout.addLayout(top_layout)

        self.filter_box = QGroupBox("显示、搜索与高级筛选")
        filter_layout = QGridLayout(self.filter_box)
        self.cmb_type_filter = QComboBox()
        self.cmb_type_filter.addItems(["全部", "仅 Lark", "仅 Ramp"])

        self.status_checks = []
        for status in LARK_STATUSES:
            chk = QCheckBox(status)
            chk.setChecked(True)
            self.status_checks.append(chk)

        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("全局搜索任意字符，点击下一个跳转到对应单元格")
        self.txt_search.textChanged.connect(self.clear_search_matches)
        self.btn_search_next = QPushButton("搜索下一个")
        self.btn_search_next.clicked.connect(self.search_next)

        self.filter_column_checks = {}
        for label, field in self.FILTER_FIELDS.items():
            chk = QCheckBox(label)
            chk.setProperty("field", field)
            self.filter_column_checks[field] = chk
        for field in ["reason", "detail", "cost_code"]:
            self.filter_column_checks[field].setChecked(True)

        self.txt_keyword_filter = QLineEdit()
        self.txt_keyword_filter.setPlaceholderText("多列组合关键词；多个值用换行或 ||，逗号按文本处理")
        self.txt_keyword_filter.textChanged.connect(self.apply_filters)
        self.txt_door_filter = QLineEdit()
        self.txt_door_filter.setPlaceholderText("门牌号精确 token，多值用逗号，如 2,2316")
        self.txt_door_filter.textChanged.connect(self.apply_filters)
        self.txt_cost_filter = QLineEdit()
        self.txt_cost_filter.setPlaceholderText("成本代码，多值用逗号")
        self.txt_cost_filter.textChanged.connect(self.apply_filters)
        self.txt_payee_filter = QLineEdit()
        self.txt_payee_filter.setPlaceholderText("收款人模糊匹配，如 CristianFer")
        self.txt_payee_filter.textChanged.connect(self.apply_filters)

        self.cmb_type_filter.currentIndexChanged.connect(self.apply_filters)
        for chk in self.status_checks:
            chk.stateChanged.connect(self.apply_filters)
        for chk in self.filter_column_checks.values():
            chk.stateChanged.connect(self.apply_filters)

        filter_layout.addWidget(QLabel("数据类型"), 0, 0)
        filter_layout.addWidget(self.cmb_type_filter, 0, 1)
        for idx, chk in enumerate(self.status_checks):
            filter_layout.addWidget(chk, 0, idx + 2)
        filter_layout.addWidget(self.txt_search, 1, 0, 1, 5)
        filter_layout.addWidget(self.btn_search_next, 1, 5)
        filter_layout.addWidget(QLabel("组合筛选列"), 2, 0)
        for idx, chk in enumerate(self.filter_column_checks.values()):
            filter_layout.addWidget(chk, 2 + idx // 6, 1 + idx % 6)
        filter_layout.addWidget(self.txt_keyword_filter, 4, 0, 1, 3)
        filter_layout.addWidget(self.txt_door_filter, 4, 3, 1, 2)
        filter_layout.addWidget(self.txt_cost_filter, 4, 5, 1, 2)
        filter_layout.addWidget(self.txt_payee_filter, 5, 0, 1, 3)
        main_layout.addWidget(self.filter_box)

        self.table = QTableWidget()
        headers = ["类型", "状态", "编号/支付时间", "项目/费用名称", "门牌号", "支付原因(H)", "支付明细(I)",
                   "成本代码(J)", "收款人(K)", "金额(L)", "附件(E/G)", "网页识别", "实际数量", "数量校验",
                   "进度", "当前状态", "打开链接", "打开文件夹"]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        main_layout.addWidget(self.table)

        bottom_layout = QHBoxLayout()
        self.lbl_task_stats = QLabel("数据：全部0 当前0 Lark0 Ramp0")
        self.lbl_file_stats = QLabel("文件：成功0")
        self.lbl_time_stats = QLabel("已耗时：00:00:00")
        stats_style = "font-size: 14px; font-weight: bold; color: #1a73e8;"
        self.lbl_task_stats.setStyleSheet(stats_style)
        self.lbl_file_stats.setStyleSheet(stats_style)
        self.lbl_time_stats.setStyleSheet(stats_style)
        bottom_layout.addWidget(self.lbl_task_stats)
        bottom_layout.addStretch()
        bottom_layout.addWidget(self.lbl_file_stats)
        bottom_layout.addStretch()
        bottom_layout.addWidget(self.lbl_time_stats)
        main_layout.addLayout(bottom_layout)

    def script_dir(self):
        return resolve_script_dir()

    def load_default_excel(self):
        default_path = os.path.join(self.script_dir(), "Lark&Ramp.xlsm")
        if not os.path.exists(default_path):
            QMessageBox.warning(self, "未找到文件", f"脚本同目录下未找到：\n{default_path}\n\n请使用“选择 Excel 文件”手动导入。")
            return
        self.load_excel(default_path)

    def select_excel_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 Lark&Ramp.xlsm", self.script_dir(), "Excel Files (*.xlsm *.xlsx)")
        if path:
            self.load_excel(path)

    def load_excel(self, path):
        try:
            df = pd.read_excel(path, sheet_name="Lark&Ramp_total", header=None, engine="openpyxl")
            self.all_records = self.parse_excel_records(df)
            if not self.all_records:
                raise ValueError("未识别到 Lark 或 Ramp 数据，请检查 B/C/F 等列是否有内容。")
            self.excel_path = path
            self.failed_task_list = []
            self.lbl_excel_status.setText(f"已导入: {os.path.basename(path)}")
            self.lbl_excel_status.setStyleSheet("color: #1e8e3e; font-weight: bold;")
            self.apply_filters()
            QMessageBox.information(self, "导入完成", f"已导入 {len(self.all_records)} 行 Lark/Ramp 数据。")
        except Exception as e:
            QMessageBox.warning(self, "Excel 导入失败", f"无法读取工作表 Lark&Ramp_total。\n错误详情：{str(e)}")

    def parse_excel_records(self, df):
        records = []
        for idx, row in df.iterrows():
            col_b = clean_text(row.iloc[1]) if len(row) > 1 else ""
            col_c = clean_text(row.iloc[2]) if len(row) > 2 else ""
            normalized_c = col_c.lower()
            if normalized_c == "ramp":
                source_type = "Ramp"
                lark_status = ""
            elif col_c in LARK_STATUSES:
                source_type = "Lark"
                lark_status = col_c
            else:
                continue

            record = {
                "record_id": len(records),
                "excel_row": idx + 1,
                "source_type": source_type,
                "lark_status": lark_status,
                "status_text": "Ramp" if source_type == "Ramp" else lark_status,
                "process_id": col_b,
                "name": clean_text(row.iloc[3]) if len(row) > 3 else "",
                "has_attachment": clean_text(row.iloc[4]) if len(row) > 4 else "",
                "link": clean_text(row.iloc[5]) if len(row) > 5 else "",
                "attachment_count": parse_int(row.iloc[6]) if len(row) > 6 else 0,
                "attachment_count_text": clean_text(row.iloc[6]) if len(row) > 6 else "",
                "reason": clean_text(row.iloc[7]) if len(row) > 7 else "",
                "detail": clean_text(row.iloc[8]) if len(row) > 8 else "",
                "cost_code": clean_text(row.iloc[9]) if len(row) > 9 else "",
                "payee": clean_text(row.iloc[10]) if len(row) > 10 else "",
                "amount": clean_text(row.iloc[11]) if len(row) > 11 else "",
                "door_numbers": clean_text(row.iloc[14]) if len(row) > 14 else "",
                "web_count_text": "等待扫描" if source_type == "Lark" else "-",
                "actual_count_text": "0" if source_type == "Lark" else "-",
                "validation_text": "等待校验" if source_type == "Lark" else "-",
                "task_status_text": "等待中" if source_type == "Lark" else "Ramp 无法下载，请去 Ramp 官网批量下载",
            }
            records.append(record)
        return records

    def selected_lark_statuses(self):
        return {chk.text() for chk in self.status_checks if chk.isChecked()}

    def selected_keyword_fields(self):
        return [chk.property("field") for chk in self.filter_column_checks.values() if chk.isChecked()]

    def apply_filters(self):
        required_attrs = ["txt_keyword_filter", "txt_door_filter", "txt_cost_filter", "txt_payee_filter", "table"]
        if not all(hasattr(self, attr) for attr in required_attrs):
            return
        type_filter = self.cmb_type_filter.currentText()
        statuses = self.selected_lark_statuses()
        keywords = split_multi_value(self.txt_keyword_filter.text())
        selected_fields = self.selected_keyword_fields()
        door_terms = split_multi_value(self.txt_door_filter.text())
        cost_terms = split_multi_value(self.txt_cost_filter.text())
        payee_terms = split_multi_value(self.txt_payee_filter.text())
        filtered = []

        for record in self.all_records:
            if type_filter == "仅 Lark" and record["source_type"] != "Lark":
                continue
            if type_filter == "仅 Ramp" and record["source_type"] != "Ramp":
                continue
            if record["source_type"] == "Lark" and record["lark_status"] not in statuses:
                continue
            if keywords and selected_fields:
                if not any(contains_any_keyword(record.get(field, ""), keywords) for field in selected_fields):
                    continue
            if door_terms:
                tokens = {token.lower() for token in tokenize_door_numbers(record.get("door_numbers", ""))}
                if not any(term.lower() in tokens for term in door_terms):
                    continue
            if cost_terms and not contains_any_keyword(record.get("cost_code", ""), cost_terms):
                continue
            if payee_terms and not any(fuzzy_match_score(term, record.get("payee", "")) >= 0.72 for term in payee_terms):
                continue
            filtered.append(record)

        if payee_terms:
            filtered.sort(key=lambda item: max((fuzzy_match_score(term, item.get("payee", "")) for term in payee_terms), default=0), reverse=True)

        self.filtered_records = filtered
        self.render_table()

    def render_table(self):
        self.search_matches = []
        self.search_match_index = -1
        self.table.setRowCount(len(self.filtered_records))
        for row, record in enumerate(self.filtered_records):
            self.set_item(row, self.COL_TYPE, record["source_type"])
            self.set_item(row, self.COL_STATUS, record["status_text"])
            self.set_item(row, self.COL_ID, record["process_id"])
            self.set_item(row, self.COL_NAME, record["name"])
            self.set_item(row, self.COL_DOOR, record["door_numbers"])
            self.set_item(row, self.COL_REASON, record["reason"])
            self.set_item(row, self.COL_DETAIL, record["detail"])
            self.set_item(row, self.COL_COST, record["cost_code"])
            self.set_item(row, self.COL_PAYEE, record["payee"])
            self.set_item(row, self.COL_AMOUNT, record["amount"])
            self.set_item(row, self.COL_ATTACHMENT, f"{record['has_attachment']} / {record['attachment_count'] or '未提供'}")
            self.set_item(row, self.COL_WEB_COUNT, record.get("web_count_text", "等待扫描"))
            self.set_item(row, self.COL_ACTUAL_COUNT, record.get("actual_count_text", "0"))
            self.set_item(row, self.COL_VALIDATION, record.get("validation_text", "等待校验"))

            progress = QProgressBar()
            progress.setValue(0)
            progress.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if record["source_type"] == "Ramp":
                progress.setFormat("Ramp 不下载")
            self.table.setCellWidget(row, self.COL_PROGRESS, progress)
            self.set_item(row, self.COL_TASK_STATUS, record.get("task_status_text", "等待中"))

            btn_link = QPushButton("打开链接")
            btn_link.setEnabled(bool(record.get("link")))
            btn_link.clicked.connect(lambda checked=False, r=row: self.open_link(r))
            self.table.setCellWidget(row, self.COL_OPEN_LINK, btn_link)

            btn_folder = QPushButton("打开文件夹")
            btn_folder.setEnabled(record["source_type"] == "Lark")
            btn_folder.clicked.connect(lambda checked=False, r=row: self.open_task_folder(r))
            self.table.setCellWidget(row, self.COL_OPEN_FOLDER, btn_folder)

        self.update_data_stats()
        self.check_ready()

    def set_item(self, row, col, text):
        item = QTableWidgetItem(clean_text(text))
        self.table.setItem(row, col, item)

    def update_data_stats(self):
        total_lark = sum(1 for record in self.all_records if record["source_type"] == "Lark")
        total_ramp = sum(1 for record in self.all_records if record["source_type"] == "Ramp")
        current_lark = sum(1 for record in self.filtered_records if record["source_type"] == "Lark")
        current_ramp = len(self.filtered_records) - current_lark
        self.lbl_task_stats.setText(f"数据：全部{len(self.all_records)} 当前{len(self.filtered_records)} Lark{current_lark}/{total_lark} Ramp{current_ramp}/{total_ramp}")

    def search_next(self):
        query = clean_text(self.txt_search.text()).lower()
        if not query:
            return
        if not self.search_matches:
            for row in range(self.table.rowCount()):
                for col in range(self.COL_OPEN_LINK):
                    item = self.table.item(row, col)
                    if item and query in item.text().lower():
                        self.search_matches.append((row, col))
            if not self.search_matches:
                QMessageBox.information(self, "搜索结果", "没有找到匹配内容。")
                return
        self.search_match_index = (self.search_match_index + 1) % len(self.search_matches)
        row, col = self.search_matches[self.search_match_index]
        self.table.setCurrentCell(row, col)
        self.table.scrollToItem(self.table.item(row, col))

    def clear_search_matches(self):
        self.search_matches = []
        self.search_match_index = -1

    def select_directory(self):
        dir_path = QFileDialog.getExistingDirectory(self, "选择文件保存主目录")
        if dir_path:
            self.save_dir = dir_path
            self.lbl_dir_status.setText(f"已选择: {self.save_dir}")
            self.lbl_dir_status.setStyleSheet("color: #1e8e3e; font-weight: bold;")
            self.check_ready()

    def check_ready(self):
        downloadable = any(record["source_type"] == "Lark" for record in self.filtered_records)
        ready = bool(self.save_dir and downloadable)
        self.btn_start.setEnabled(ready)
        self.btn_start.setStyleSheet("background-color: #1a73e8; color: white; font-weight: bold;" if ready else "")

    def start_download_initial(self):
        self.auto_retries_current = 0
        self.start_download()

    def build_worker_data(self, source_records):
        worker_data = []
        save_mode = self.cmb_save_mode.currentData()
        for row, record in enumerate(self.table_model.records):
            if record.get("_row_type") == "cost_subtotal" or record.get("source_type") != "Lark":
                continue
            task = record.copy()
            task["row_idx"] = row
            task["save_mode"] = save_mode
            worker_data.append(task)
        return worker_data

    def start_download(self):
        ramp_count = sum(1 for record in self.filtered_records if record["source_type"] == "Ramp")
        worker_data = self.build_worker_data(self.filtered_records)
        if ramp_count:
            QMessageBox.information(self, "Ramp 已跳过", f"当前筛选结果包含 {ramp_count} 条 Ramp 流程。Ramp 无法由本工具下载，请自行去 Ramp 官网批量下载文件。")
        if not worker_data:
            QMessageBox.information(self, "无可下载任务", "当前筛选结果没有可下载的 Lark 流程。")
            return

        self.btn_start.setEnabled(False)
        self.btn_auto_excel.setEnabled(False)
        self.btn_select_excel.setEnabled(False)
        self.btn_retry_failed.setEnabled(False)
        self.cmb_save_mode.setEnabled(False)
        self.filter_box.setEnabled(False)
        self.failed_task_list = []
        self.task_list = [task.copy() for task in worker_data]
        self.active_tasks_by_row = {task["row_idx"]: task.copy() for task in worker_data}

        self.worker = DownloadWorker(worker_data, self.save_dir, self.chk_show_browser.isChecked())
        self.worker.update_task_status.connect(self.update_row_status)
        self.worker.update_file_count.connect(self.update_row_file_count)
        self.worker.update_actual_count.connect(self.update_row_actual_count)
        self.worker.update_validation.connect(self.update_row_validation)
        self.worker.update_task_progress.connect(self.update_row_progress)
        self.worker.update_global_stats.connect(self.update_global_dash)
        self.worker.require_login_signal.connect(self.show_login_warning)
        self.worker.finished_signal.connect(self.on_download_finished)
        self.worker.emit_global_stats()
        self.worker.start()

    def show_login_warning(self):
        QMessageBox.information(self, "需要授权", "系统检测到您尚未登录当前下载页面。\n\n请在刚刚弹出的浏览器窗口中完成 Lark 或 Ramp 登录，程序会自动识别并继续执行接下来的下载任务。")

    def on_download_finished(self):
        if self.failed_task_list and self.auto_retries_current < self.MAX_AUTO_RETRIES:
            self.auto_retries_current += 1
            print(f"【自动触发】检测到 {len(self.failed_task_list)} 个失败或遗漏任务，准备进行第 {self.auto_retries_current} 次全自动重试...")
            QTimer.singleShot(3000, self.auto_execute_retry)
        else:
            self.btn_auto_excel.setEnabled(True)
            self.btn_select_excel.setEnabled(True)
            self.btn_select_dir.setEnabled(True)
            self.cmb_save_mode.setEnabled(True)
            self.filter_box.setEnabled(True)
            self.check_ready()
            self.btn_retry_failed.setEnabled(len(self.failed_task_list) > 0)
            if self.failed_task_list:
                QMessageBox.warning(self, "部分任务未完成", f"经过 {self.auto_retries_current} 次自动重试后，仍有 {len(self.failed_task_list)} 个任务未能下载完整。\n\n这可能是因为页面结构异常或被飞书彻底阻断，请查阅表格中的错误原因。")
            else:
                QMessageBox.information(self, "完成", "筛选出的 Lark 单据已按照数量校验规则执行完毕。")

    def auto_execute_retry(self):
        self.retry_failed_tasks()
        self.start_download()

    def retry_failed_tasks(self):
        if not self.failed_task_list:
            QMessageBox.information(self, "提示", "当前没有失败任务可重试。")
            return
        self.filtered_records = [item.copy() for item in self.failed_task_list]
        self.failed_task_list = []
        self.render_table()
        self.btn_retry_failed.setEnabled(False)

    def open_link(self, row):
        if row >= len(self.filtered_records):
            return
        url = clean_text(self.filtered_records[row].get("link", ""))
        if not url:
            QMessageBox.information(self, "提示", "该流程没有链接。")
            return
        webbrowser.open(url)

    def open_task_folder(self, row):
        if row >= len(self.filtered_records):
            return
        if not self.save_dir:
            return
        record = self.filtered_records[row].copy()
        record["save_mode"] = self.cmb_save_mode.currentData()
        folder_path = build_task_dir(self.save_dir, record)
        if not os.path.isdir(folder_path):
            QMessageBox.information(self, "提示", f"该任务文件夹还不存在：\n{folder_path}")
            return
        os.startfile(folder_path)

    def update_row_status(self, row, text):
        if row < len(self.filtered_records):
            self.filtered_records[row]["task_status_text"] = text
        self.set_item(row, self.COL_TASK_STATUS, text)
        if row in self.active_tasks_by_row:
            task_copy = self.active_tasks_by_row[row].copy()
            task_copy["task_status_text"] = text
            if "失败" in text or "超时" in text or "未定位到下载入口" in text or "未捕获下载" in text or "❌" in text or "数量不符" in text:
                if not any(item.get("record_id") == task_copy.get("record_id") for item in self.failed_task_list):
                    self.failed_task_list.append(task_copy)
                    self.btn_retry_failed.setEnabled(True)

    def update_row_file_count(self, row, count):
        if row < len(self.filtered_records):
            self.filtered_records[row]["web_count_text"] = f"{count} 个文件"
        self.set_item(row, self.COL_WEB_COUNT, f"{count} 个文件")

    def update_row_actual_count(self, row, count):
        if row < len(self.filtered_records):
            self.filtered_records[row]["actual_count_text"] = f"{count}"
        self.set_item(row, self.COL_ACTUAL_COUNT, f"{count}")

    def update_row_validation(self, row, text):
        if row < len(self.filtered_records):
            self.filtered_records[row]["validation_text"] = text
        item = QTableWidgetItem(text)
        if "❌" in text:
            item.setForeground(Qt.GlobalColor.red)
        elif "✅" in text:
            item.setForeground(Qt.GlobalColor.darkGreen)
        self.table.setItem(row, self.COL_VALIDATION, item)

    def update_row_progress(self, row, downloaded, total):
        progress_bar = self.table.cellWidget(row, self.COL_PROGRESS)
        if progress_bar and total > 0:
            val = int((downloaded / total) * 100)
            progress_bar.setValue(val)
            progress_bar.setFormat(f"已下 {downloaded}/{total} (%p%)")

    def update_global_dash(self, total_success, completed_tasks, failed_tasks, skipped_tasks, remaining_tasks, elapsed_sec):
        self.lbl_task_stats.setText(f"任务：成功{completed_tasks} 失败{failed_tasks} 跳过{skipped_tasks} 剩余{remaining_tasks}")
        self.lbl_file_stats.setText(f"文件：成功{total_success}")
        m, s = divmod(int(elapsed_sec), 60)
        h, m = divmod(m, 60)
        self.lbl_time_stats.setText(f"已耗时：{h:02d}:{m:02d}:{s:02d}")


class CheckableComboBox(QComboBox):
    checkedChanged = pyqtSignal()

    def __init__(self, placeholder="请选择", parent=None, line_edit_read_only=True):
        super().__init__(parent)
        self.placeholder = placeholder
        self._keep_popup_open = False
        self.setModel(QStandardItemModel(self))
        self.view().pressed.connect(self.toggle_item)
        self.setEditable(True)
        self.lineEdit().setReadOnly(line_edit_read_only)
        self.lineEdit().setPlaceholderText(placeholder)

    def add_check_item(self, text, data=None, checked=False):
        item = QStandardItem(text)
        item.setData(data if data is not None else text)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        item.setData(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
        self.model().appendRow(item)
        self.refresh_text()

    def clear_items(self):
        self.model().clear()
        self.refresh_text()

    def toggle_item(self, index):
        item = self.model().itemFromIndex(index)
        if not item:
            return
        checked = item.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
        item.setData(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        self.refresh_text()
        self._keep_popup_open = True
        self.checkedChanged.emit()

    def hidePopup(self):
        if self._keep_popup_open:
            self._keep_popup_open = False
            return
        super().hidePopup()

    def checked_data(self):
        data = []
        for row in range(self.model().rowCount()):
            item = self.model().item(row)
            if item.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked:
                data.append(item.data())
        return data

    def checked_texts(self):
        texts = []
        for row in range(self.model().rowCount()):
            item = self.model().item(row)
            if item.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked:
                texts.append(item.text())
        return texts

    def items_data(self):
        items = []
        for row in range(self.model().rowCount()):
            item = self.model().item(row)
            items.append((item.text(), item.data()))
        return items

    def set_checked_data(self, values):
        values = set(values)
        for row in range(self.model().rowCount()):
            item = self.model().item(row)
            state = Qt.CheckState.Checked if item.data() in values else Qt.CheckState.Unchecked
            item.setData(state, Qt.ItemDataRole.CheckStateRole)
        self.refresh_text()
        self.checkedChanged.emit()

    def set_all_checked(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.model().rowCount()):
            self.model().item(row).setData(state, Qt.ItemDataRole.CheckStateRole)
        self.refresh_text()
        self.checkedChanged.emit()

    def refresh_text(self):
        texts = self.checked_texts()
        if not texts:
            display = ""
        elif len(texts) <= 3:
            display = "、".join(texts)
        else:
            display = f"已选择 {len(texts)} 项"
        self.lineEdit().setText(display)


class ClickLineEdit(QLineEdit):
    clicked = pyqtSignal()

    def mousePressEvent(self, event):
        self.clicked.emit()
        super().mousePressEvent(event)


class DoorFilterWidget(QWidget):
    checkedChanged = pyqtSignal()
    searchChanged = pyqtSignal()

    def __init__(self, placeholder="输入门牌号或点击下拉勾选；多个输入用换行或 ||", parent=None):
        super().__init__(parent)
        self.placeholder = placeholder
        self.items = []
        self.selected = set()
        self.item_by_value = {}
        self.suppress_item_change = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self.chips_widget = QWidget()
        self.chips_layout = QHBoxLayout(self.chips_widget)
        self.chips_layout.setContentsMargins(0, 0, 0, 0)
        self.chips_layout.setSpacing(4)
        layout.addWidget(self.chips_widget)

        self.main_edit = ClickLineEdit()
        self.main_edit.setPlaceholderText(self.placeholder)
        self.main_edit.setClearButtonEnabled(True)
        layout.addWidget(self.main_edit)

        self.popup = QFrame(self, Qt.WindowType.Popup)
        self.popup.setFrameShape(QFrame.Shape.StyledPanel)
        self.popup.setStyleSheet("QFrame { background: white; border: 1px solid #c9d6ea; border-radius: 6px; }")
        popup_layout = QVBoxLayout(self.popup)
        popup_layout.setContentsMargins(8, 8, 8, 8)
        popup_layout.setSpacing(6)

        self.popup_search = QLineEdit()
        self.popup_search.setPlaceholderText("输入搜索或筛选门牌号，多个用换行或 ||")
        self.popup_search.setClearButtonEnabled(True)
        popup_layout.addWidget(self.popup_search)

        self.lst_values = QListWidget()
        self.lst_values.setMinimumHeight(260)
        popup_layout.addWidget(self.lst_values)

        buttons = QHBoxLayout()
        self.btn_select_matches = QPushButton("勾选匹配项")
        self.btn_clear_selected = QPushButton("清空已选")
        self.btn_done = QPushButton("筛选完成")
        buttons.addWidget(self.btn_select_matches)
        buttons.addWidget(self.btn_clear_selected)
        buttons.addStretch()
        buttons.addWidget(self.btn_done)
        popup_layout.addLayout(buttons)

        self.main_edit.clicked.connect(self.show_popup)
        self.main_edit.textEdited.connect(self.on_main_text_edited)
        self.popup_search.textChanged.connect(self.on_popup_search_changed)
        self.lst_values.itemChanged.connect(self.on_item_changed)
        self.btn_select_matches.clicked.connect(self.select_visible_matches)
        self.btn_clear_selected.clicked.connect(self.clear_selected)
        self.btn_done.clicked.connect(self.popup.hide)
        self.refresh_chips()

    def lineEdit(self):
        return self.main_edit

    def clear_items(self):
        self.items = []
        self.selected.clear()
        self.item_by_value.clear()
        self.lst_values.clear()
        self.main_edit.clear()
        self.popup_search.clear()
        self.refresh_chips()

    def add_check_item(self, text, data=None, checked=False):
        value = data if data is not None else text
        self.items.append((text, value))
        item = QListWidgetItem(text)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setData(Qt.ItemDataRole.UserRole, value)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.lst_values.addItem(item)
        self.item_by_value[value] = item
        if checked:
            self.selected.add(value)

    def checked_data(self):
        return list(self.selected)

    def selected_values(self):
        return self.checked_data()

    def checked_texts(self):
        return [text for text, value in self.items if value in self.selected]

    def selected_texts(self):
        return self.checked_texts()

    def set_checked_data(self, values):
        self.selected = set(values)
        self.sync_list_checks()
        self.refresh_chips()
        self.checkedChanged.emit()

    def search_terms(self):
        return [term.lower() for term in split_multi_value(self.main_edit.text())]

    def show_popup(self):
        self.popup_search.setText(self.main_edit.text())
        self.filter_popup_items()
        width = max(self.width(), 420)
        self.popup.resize(width, 360)
        self.popup.move(self.mapToGlobal(self.rect().bottomLeft()))
        self.popup.show()
        self.popup_search.setFocus()
        self.popup_search.selectAll()

    def on_main_text_edited(self, text):
        self.popup_search.setText(text)
        self.filter_popup_items()
        self.refresh_chips()
        self.searchChanged.emit()

    def on_popup_search_changed(self, text):
        if self.main_edit.text() != text:
            self.main_edit.setText(text)
        self.filter_popup_items()
        self.refresh_chips()
        self.searchChanged.emit()

    def filter_popup_items(self):
        terms = [normalize_for_search(term) for term in self.search_terms() if normalize_for_search(term)]
        first_match = None
        for row in range(self.lst_values.count()):
            item = self.lst_values.item(row)
            matched = not terms or any(term in normalize_for_search(item.text()) for term in terms)
            item.setHidden(not matched)
            if matched and first_match is None:
                first_match = item
        if first_match:
            self.lst_values.scrollToItem(first_match, QAbstractItemView.ScrollHint.PositionAtTop)
            self.lst_values.setCurrentItem(first_match)

    def on_item_changed(self, item):
        if self.suppress_item_change:
            return
        value = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self.selected.add(value)
        else:
            self.selected.discard(value)
        self.refresh_chips()
        self.checkedChanged.emit()

    def select_visible_matches(self):
        self.suppress_item_change = True
        try:
            for row in range(self.lst_values.count()):
                item = self.lst_values.item(row)
                if not item.isHidden():
                    item.setCheckState(Qt.CheckState.Checked)
                    self.selected.add(item.data(Qt.ItemDataRole.UserRole))
        finally:
            self.suppress_item_change = False
        self.refresh_chips()
        self.checkedChanged.emit()

    def clear_selected(self):
        self.selected.clear()
        self.sync_list_checks()
        self.refresh_chips()
        self.checkedChanged.emit()

    def remove_selected_value(self, value):
        self.selected.discard(value)
        item = self.item_by_value.get(value)
        if item:
            self.suppress_item_change = True
            item.setCheckState(Qt.CheckState.Unchecked)
            self.suppress_item_change = False
        self.refresh_chips()
        self.checkedChanged.emit()

    def remove_typed_term(self, index):
        terms = split_multi_value(self.main_edit.text())
        if 0 <= index < len(terms):
            terms.pop(index)
            text = ", ".join(terms)
            self.main_edit.setText(text)
            self.popup_search.setText(text)
            self.filter_popup_items()
            self.refresh_chips()
            self.searchChanged.emit()

    def sync_list_checks(self):
        self.suppress_item_change = True
        try:
            for row in range(self.lst_values.count()):
                item = self.lst_values.item(row)
                state = Qt.CheckState.Checked if item.data(Qt.ItemDataRole.UserRole) in self.selected else Qt.CheckState.Unchecked
                item.setCheckState(state)
        finally:
            self.suppress_item_change = False

    def refresh_chips(self):
        while self.chips_layout.count():
            child = self.chips_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
        texts = self.checked_texts()
        typed_terms = split_multi_value(self.main_edit.text())
        if not texts and not typed_terms:
            label = QLabel("已筛选门牌号：未选择，当前不展示数据")
            label.setStyleSheet("color: #5f6368;")
            self.chips_layout.addWidget(label)
            self.chips_layout.addStretch()
            return
        self.chips_layout.addWidget(QLabel("已筛选门牌号："))
        for text, value in [(text, value) for text, value in self.items if value in self.selected][:12]:
            chip = QPushButton(f"{text} x")
            chip.setStyleSheet("QPushButton { padding: 2px 8px; border-radius: 10px; background: #e8f0fe; color: #174ea6; }")
            chip.clicked.connect(lambda checked=False, v=value: self.remove_selected_value(v))
            self.chips_layout.addWidget(chip)
        if len(texts) > 12:
            self.chips_layout.addWidget(QLabel(f"等 {len(texts)} 项"))
        for idx, term in enumerate(typed_terms):
            chip = QPushButton(f"输入:{term} x")
            chip.setStyleSheet("QPushButton { padding: 2px 8px; border-radius: 10px; background: #e6f4ea; color: #188038; }")
            chip.clicked.connect(lambda checked=False, i=idx: self.remove_typed_term(i))
            self.chips_layout.addWidget(chip)
        self.chips_layout.addStretch()


class RecordTableModel(QAbstractTableModel):
    COLUMNS = [
        ("display_type", "类型"),
        ("status_text", "流程状态"),
        ("process_id", "编号/支付时间"),
        ("name", "项目/费用名称"),
        ("door_numbers", "门牌号"),
        ("reason", "支付原因"),
        ("detail", "支付明细"),
        ("cost_code", "成本代码"),
        ("payer", "付款人"),
        ("payee", "收款人"),
        ("amount", "流程金额"),
        ("attachment_display", "附件及数量"),
        ("web_count_text", "网页识别数量"),
        ("actual_count_text", "实际下载数量"),
        ("validation_text", "数量校验"),
        ("progress_text", "下载进度"),
        ("task_status_text", "下载状态"),
        ("link_action", "链接"),
        ("folder_action", "文件夹"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.records = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.records)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.COLUMNS)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        record = self.records[index.row()]
        key = self.COLUMNS[index.column()][0]
        is_subtotal = record.get("_row_type") == "cost_subtotal"
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if key == "attachment_display":
                if is_subtotal:
                    return record.get("attachment_display", "")
                return f"{record.get('has_attachment', '')} / {record.get('attachment_count') or '未提供'}"
            if key == "link_action":
                if is_subtotal:
                    return ""
                return "双击打开" if record.get("link") else ""
            if key == "folder_action":
                if is_subtotal:
                    return ""
                return "双击打开"
            return clean_text(record.get(key, ""))
        if role == Qt.ItemDataRole.ToolTipRole:
            if is_subtotal:
                return clean_text(record.get("_tooltip", "成本代码小计行"))
            if key == "link_action":
                return "双击可以打开该行链接"
            return clean_text(record.get(key, ""))
        if is_subtotal and role == Qt.ItemDataRole.BackgroundRole:
            return QBrush(QColor("#e8f0fe"))
        if is_subtotal and role == Qt.ItemDataRole.FontRole:
            font = QFont()
            font.setBold(True)
            return font
        if role == Qt.ItemDataRole.ForegroundRole:
            if is_subtotal:
                return QBrush(QColor("#174ea6"))
            text = clean_text(record.get(key, ""))
            if "❌" in text or "失败" in text:
                return QBrush(QColor("#d93025"))
            if "✅" in text or "完成" in text:
                return QBrush(QColor("#188038"))
            if key == "link_action" and record.get("link"):
                return QBrush(QColor("#1a73e8"))
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if key in {"display_type", "source_type", "status_text", "web_count_text", "actual_count_text", "progress_text", "link_action", "folder_action"}:
                return Qt.AlignmentFlag.AlignCenter
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            key, label = self.COLUMNS[section]
            parent = self.parent()
            is_filtered = bool(getattr(parent, "column_filters", {}).get(key))
            sort_columns = getattr(parent, "sort_columns", [])
            sort_index = next((idx for idx, item in enumerate(sort_columns) if item[0] == key), -1)
            is_sorted = sort_index >= 0
            if role == Qt.ItemDataRole.DisplayRole:
                if is_sorted:
                    arrow = "▲" if sort_columns[sort_index][1] == Qt.SortOrder.AscendingOrder else "▼"
                    return f"{label} {arrow}{sort_index + 1}"
                return label
            if role == Qt.ItemDataRole.BackgroundRole and is_sorted:
                return QBrush(QColor("#d2e3fc"))
            if is_filtered and role == Qt.ItemDataRole.BackgroundRole:
                return QBrush(QColor("#fbbc04"))
            if (is_filtered or is_sorted) and role == Qt.ItemDataRole.ForegroundRole:
                return QBrush(QColor("#202124"))
            if role == Qt.ItemDataRole.ToolTipRole and (is_filtered or is_sorted):
                parts = []
                if is_filtered:
                    parts.append("已启用列筛选")
                if is_sorted:
                    direction = "升序" if sort_columns[sort_index][1] == Qt.SortOrder.AscendingOrder else "降序"
                    parts.append(f"排序 {sort_index + 1}: {direction}")
                return f"{label} " + "，".join(parts)
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return section + 1
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def set_records(self, records):
        self.beginResetModel()
        self.records = records
        self.endResetModel()

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        if not (0 <= column < len(self.COLUMNS)):
            return
        key = self.COLUMNS[column][0]
        reverse = order == Qt.SortOrder.DescendingOrder

        def sort_key(record):
            if record.get("_row_type") == "cost_subtotal":
                return (1, "")
            if key == "amount":
                return (0, record.get("amount_value", 0.0))
            if key == "process_id":
                payment_date = record.get("payment_date")
                return (0, payment_date or datetime.min.date(), clean_text(record.get(key, "")))
            return (0, clean_text(record.get(key, "")).casefold())

        self.layoutAboutToBeChanged.emit()
        self.records.sort(key=sort_key, reverse=reverse)
        self.layoutChanged.emit()

    def update_record(self, row, updates):
        if 0 <= row < len(self.records):
            self.records[row].update(updates)
            top_left = self.index(row, 0)
            bottom_right = self.index(row, self.columnCount() - 1)
            self.dataChanged.emit(top_left, bottom_right, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ForegroundRole])

    def column_key(self, col):
        return self.COLUMNS[col][0]

    def column_label(self, col):
        return self.COLUMNS[col][1]


class SearchDialog(QDialog):
    def __init__(self, parent, target_grid=None):
        super().__init__(parent)
        self.parent_window = parent
        # 当 target_grid 不为 None 时，搜索/跳转/替换都绑定在该 Grid 上；
        # 否则回落到主窗口的 _v2_dyn_grid，保持旧行为。
        self._target_grid = target_grid
        self.matches = []
        self.match_index = -1
        self.setWindowTitle("Ctrl+F 检索")
        self.resize(520, 360)
        self.setWindowModality(Qt.WindowModality.NonModal)

        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.txt_query = QLineEdit()
        self.txt_query.setPlaceholderText("输入关键词，检索当前筛选结果")
        self.btn_search = QPushButton("检索全部")
        self.btn_prev = QPushButton("上一个")
        self.btn_next = QPushButton("下一个")
        controls.addWidget(self.txt_query)
        controls.addWidget(self.btn_search)
        controls.addWidget(self.btn_prev)
        controls.addWidget(self.btn_next)
        layout.addLayout(controls)
        replace_controls = QHBoxLayout()
        self.txt_replace = QLineEdit()
        self.txt_replace.setPlaceholderText("替换为…")
        self.btn_replace = QPushButton("替换当前")
        self.btn_replace_all = QPushButton("全部替换")
        replace_controls.addWidget(self.txt_replace)
        replace_controls.addWidget(self.btn_replace)
        replace_controls.addWidget(self.btn_replace_all)
        layout.addLayout(replace_controls)
        self.lst_results = QListWidget()
        layout.addWidget(self.lst_results)

        self.btn_search.clicked.connect(self.search_all)
        self.btn_prev.clicked.connect(lambda: self.jump(-1))
        self.btn_next.clicked.connect(lambda: self.jump(1))
        self.btn_replace.clicked.connect(self.replace_current)
        self.btn_replace_all.clicked.connect(self.replace_all)
        self.lst_results.itemClicked.connect(self.jump_to_item)
        self.txt_query.returnPressed.connect(self.search_all)

    def _resolve_target_grid(self):
        """优先使用构造时绑定的 Grid（如拆分行独立窗口的 grid），
        否则回落到主窗口的 v2 主 Grid。"""
        if self._target_grid is not None:
            return self._target_grid
        return getattr(self.parent_window, "_v2_dyn_grid", None)

    def _scroll_grid_to(self, grid, row_id, col_key):
        try:
            model = grid.grid_model()
        except Exception:
            return
        row_idx = model.row_for_id(row_id)
        if row_idx is None:
            return
        cols = model.columns()
        try:
            col_idx = next(i for i, c in enumerate(cols) if c.key == col_key)
        except StopIteration:
            col_idx = 0
        index = model.index(row_idx, col_idx)
        grid.setCurrentIndex(index)
        grid.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
        grid.setFocus(Qt.FocusReason.OtherFocusReason)

    def search_all(self):
        query = normalize_for_search(self.txt_query.text())
        self.lst_results.clear()
        self.matches = []
        self.match_index = -1
        if not query:
            return
        grid = self._resolve_target_grid()
        if USE_NEW_GRID and grid is not None:
            model = grid.grid_model()
            rows = model.rows()
            cols = model.columns()
            for row_idx, row in enumerate(rows):
                if getattr(row, "is_group", False):
                    continue
                for col_idx, col in enumerate(cols):
                    display = row.cells.get(col.key, "")
                    if query in normalize_for_search(display):
                        pos = ("v2", row.row_id, col.key)
                        self.matches.append(pos)
                        item = QListWidgetItem(
                            f"第 {row_idx + 1} 行 | {col.label}: {clean_text(display)[:120]}"
                        )
                        item.setData(Qt.ItemDataRole.UserRole, pos)
                        self.lst_results.addItem(item)
            if not self.matches:
                self.lst_results.addItem("没有找到匹配内容。")
            else:
                self.jump(1)
            return
        model = self.parent_window.table_model
        for row, record in enumerate(model.records):
            for col, (key, label) in enumerate(model.COLUMNS):
                if key in {"link_action", "folder_action"}:
                    continue
                display = model.data(model.index(row, col), Qt.ItemDataRole.DisplayRole)
                if query in normalize_for_search(display):
                    self.matches.append((row, col))
                    item = QListWidgetItem(f"第 {row + 1} 行 | {label}: {clean_text(display)[:120]}")
                    item.setData(Qt.ItemDataRole.UserRole, (row, col))
                    self.lst_results.addItem(item)
        if not self.matches:
            self.lst_results.addItem("没有找到匹配内容。")
        else:
            self.jump(1)

    def jump_to_item(self, item):
        pos = item.data(Qt.ItemDataRole.UserRole)
        if not pos:
            return
        if isinstance(pos, tuple) and pos and pos[0] == "v2":
            grid = self._resolve_target_grid()
            if grid is not None:
                _, row_id, col_key = pos
                self._scroll_grid_to(grid, row_id, col_key)
            else:
                self.parent_window.jump_to_cell(pos)
        else:
            self.parent_window.jump_to_cell(*pos)

    def jump(self, step):
        if not self.matches:
            self.search_all()
            if not self.matches:
                return
        self.match_index = (self.match_index + step) % len(self.matches)
        pos = self.matches[self.match_index]
        if isinstance(pos, tuple) and pos and pos[0] == "v2":
            grid = self._resolve_target_grid()
            if grid is not None:
                _, row_id, col_key = pos
                self._scroll_grid_to(grid, row_id, col_key)
            else:
                self.parent_window.jump_to_cell(pos)
        else:
            row, col = pos
            self.parent_window.jump_to_cell(row, col)
        self.lst_results.setCurrentRow(self.match_index)

    def replace_current(self):
        if not self.matches:
            self.search_all()
        if not self.matches:
            return
        if self.match_index < 0:
            self.match_index = 0
        if self._replace_match(self.matches[self.match_index]):
            self.search_all()

    def replace_all(self):
        if not self.matches:
            self.search_all()
        count = 0
        for pos in list(self.matches):
            if self._replace_match(pos):
                count += 1
        QMessageBox.information(self, "替换完成", f"已替换 {count} 个单元格。")
        self.search_all()

    def _replace_match(self, pos) -> bool:
        query = self.txt_query.text()
        replacement = self.txt_replace.text()
        if not query:
            return False
        if isinstance(pos, tuple) and pos and pos[0] == "v2":
            _, row_id, col_key = pos
            grid = self._resolve_target_grid()
            if grid is None:
                return False
            model = grid.grid_model()
            row = next((r for r in model.rows() if r.row_id == row_id), None)
            if row is None:
                return False
            old = str(row.cells.get(col_key, ""))
            new = old.replace(query, replacement)
            if new == old:
                return False
            record_id = self.parent_window._v2_row_id_to_record_id(row_id)
            self.parent_window._v2_write_cell(record_id, col_key, new, row_id=row_id, old_value=old)
            return True
        row, col = pos
        model = self.parent_window.table_model
        if not (0 <= row < len(model.records)):
            return False
        key = model.column_key(col)
        old = clean_text(model.data(model.index(row, col), Qt.ItemDataRole.DisplayRole))
        new = old.replace(query, replacement)
        if new == old:
            return False
        model.records[row][key] = new
        model.update_record(row, {key: new})
        return True


# 项目 3: ComboConditionRow 类已移除（旧组合条件检索栏 UI）。
# 真实的组合筛选 UI 改为 lark_pro.views.combo_filter.ComboFilterPanel。


class ColumnFilterDialog(QDialog):
    def __init__(self, title, values, selected_values, field=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(500, 680)
        self.check_state_changed = False
        self.field = field
        self.current_filter = self.normalize_filter(selected_values, values)
        layout = QVBoxLayout(self)
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("搜索候选值；多个关键词用逗号/分号/换行分隔")
        layout.addWidget(self.txt_search)

        keyword_layout = QGridLayout()
        self.txt_include = QLineEdit()
        self.txt_include.setPlaceholderText("包含关键词，可输入空格和任意字符")
        self.txt_exclude = QLineEdit()
        self.txt_exclude.setPlaceholderText("不包含关键词，可输入一个或多个字符")
        self.txt_include.setText(", ".join(self.current_filter.get("include_terms", [])))
        self.txt_exclude.setText(", ".join(self.current_filter.get("exclude_terms", [])))
        keyword_layout.addWidget(QLabel("包含"), 0, 0)
        keyword_layout.addWidget(self.txt_include, 0, 1)
        keyword_layout.addWidget(QLabel("不包含"), 1, 0)
        keyword_layout.addWidget(self.txt_exclude, 1, 1)
        layout.addLayout(keyword_layout)

        self.date_box = QWidget()
        date_layout = QHBoxLayout(self.date_box)
        date_layout.setContentsMargins(0, 0, 0, 0)
        self.cmb_date_mode = QComboBox()
        self.cmb_date_mode.addItem("不筛选时间", "none")
        self.cmb_date_mode.addItem("按年", "year")
        self.cmb_date_mode.addItem("按月", "month")
        self.cmb_date_mode.addItem("按日", "day")
        self.cmb_date_mode.addItem("按区间", "range")
        default_date = QDate.currentDate()
        self.date_from = QDateEdit(default_date)
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("yyyy-MM-dd")
        self.date_to = QDateEdit(default_date)
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("yyyy-MM-dd")
        date_layout.addWidget(QLabel("时间筛选"))
        date_layout.addWidget(self.cmb_date_mode)
        date_layout.addWidget(self.date_from)
        date_layout.addWidget(QLabel("至"))
        date_layout.addWidget(self.date_to)
        layout.addWidget(self.date_box)
        self.date_box.setVisible(field == "process_id")
        self.restore_date_filter()

        search_btns = QHBoxLayout()
        self.btn_match = QPushButton("仅保留输入匹配项")
        self.btn_clear_search = QPushButton("清空输入")
        search_btns.addWidget(self.btn_match)
        search_btns.addWidget(self.btn_clear_search)
        search_btns.addStretch()
        layout.addLayout(search_btns)
        btns = QHBoxLayout()
        self.btn_all = QPushButton("全选")
        self.btn_none = QPushButton("全不选")
        self.btn_invert = QPushButton("反选")
        self.btn_ok = QPushButton("筛选完成")
        self.btn_cancel = QPushButton("取消")
        btns.addWidget(self.btn_all)
        btns.addWidget(self.btn_none)
        btns.addWidget(self.btn_invert)
        btns.addStretch()
        btns.addWidget(self.btn_ok)
        btns.addWidget(self.btn_cancel)
        self.lst_values = QListWidget()
        layout.addWidget(self.lst_values, 1)
        layout.addLayout(btns)
        allowed_values = self.current_filter.get("allowed")
        selected_values = set(values) if allowed_values is None else set(allowed_values)
        for value in values:
            item = QListWidgetItem(value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if value in selected_values else Qt.CheckState.Unchecked)
            self.lst_values.addItem(item)
        self.lst_values.itemChanged.connect(self.mark_check_state_changed)
        self.txt_search.textChanged.connect(self.filter_values)
        self.btn_match.clicked.connect(self.keep_search_matches_checked)
        self.btn_clear_search.clicked.connect(self.txt_search.clear)
        self.btn_all.clicked.connect(lambda: self.set_visible_checked(True))
        self.btn_none.clicked.connect(lambda: self.set_visible_checked(False))
        self.btn_invert.clicked.connect(self.invert_visible_checked)
        self.btn_ok.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)

    def normalize_filter(self, selected_values, values):
        if isinstance(selected_values, dict):
            data = selected_values.copy()
            if data.get("allowed") is not None:
                data["allowed"] = set(data["allowed"])
            return data
        return {
            "allowed": None if selected_values is None else set(selected_values),
            "include_terms": [],
            "exclude_terms": [],
            "date_mode": "none",
            "date_from": None,
            "date_to": None,
        }

    def restore_date_filter(self):
        mode = self.current_filter.get("date_mode", "none")
        idx = self.cmb_date_mode.findData(mode)
        if idx >= 0:
            self.cmb_date_mode.setCurrentIndex(idx)
        for attr, widget in (("date_from", self.date_from), ("date_to", self.date_to)):
            value = self.current_filter.get(attr)
            if value:
                widget.setDate(QDate(value.year, value.month, value.day))

    def mark_check_state_changed(self, item):
        self.check_state_changed = True

    def search_terms(self):
        return [term.casefold() for term in split_filter_terms(self.txt_search.text()) if term]

    def item_matches_terms(self, item, terms):
        if not terms:
            return True
        value = item.text().casefold()
        return any(term in value for term in terms)

    def filter_values(self, text):
        terms = self.search_terms()
        for row in range(self.lst_values.count()):
            item = self.lst_values.item(row)
            item.setHidden(not self.item_matches_terms(item, terms))

    def set_visible_checked(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.lst_values.count()):
            item = self.lst_values.item(row)
            if not item.isHidden():
                item.setCheckState(state)

    def invert_visible_checked(self):
        for row in range(self.lst_values.count()):
            item = self.lst_values.item(row)
            if item.isHidden():
                continue
            state = Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked
            item.setCheckState(state)

    def keep_search_matches_checked(self):
        terms = self.search_terms()
        if not terms:
            return
        for row in range(self.lst_values.count()):
            item = self.lst_values.item(row)
            state = Qt.CheckState.Checked if self.item_matches_terms(item, terms) else Qt.CheckState.Unchecked
            item.setCheckState(state)

    def selected_values(self):
        terms = self.search_terms()
        if terms and not self.check_state_changed:
            values = set()
            for row in range(self.lst_values.count()):
                item = self.lst_values.item(row)
                if self.item_matches_terms(item, terms):
                    values.add(item.text())
        else:
            values = set()
            for row in range(self.lst_values.count()):
                item = self.lst_values.item(row)
                if item.checkState() == Qt.CheckState.Checked:
                    values.add(item.text())
        return {
            "allowed": values,
            "include_terms": split_filter_terms(self.txt_include.text()),
            "exclude_terms": split_filter_terms(self.txt_exclude.text()),
            "date_mode": self.cmb_date_mode.currentData() if self.field == "process_id" else "none",
            "date_from": self.date_from.date().toPyDate(),
            "date_to": self.date_to.date().toPyDate(),
        }


class CollapsiblePanel(QWidget):
    toggled = pyqtSignal()

    def __init__(self, title, content, parent=None, expanded=True):
        super().__init__(parent)
        self.content = content
        self.title = title
        self.expanded = bool(expanded)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.header_widget = QWidget()
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        self.btn_toggle = QToolButton()
        self.btn_toggle.setText("-" if self.expanded else "+")
        self.btn_toggle.setFixedWidth(28)
        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet("font-size: 13px; font-weight: bold; color: #174ea6;")
        header.addWidget(self.btn_toggle)
        header.addWidget(self.lbl_title)
        header.addStretch()
        self.header_widget.setLayout(header)
        layout.addWidget(self.header_widget)
        layout.addWidget(content)
        self.btn_toggle.clicked.connect(self.toggle_content)
        self.content.setVisible(self.expanded)
        if self.expanded:
            self.setMaximumHeight(16777215)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        else:
            self.setMaximumHeight(self.header_widget.sizeHint().height() + 4)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def toggle_content(self):
        visible = not self.content.isVisible()
        self.content.setVisible(visible)
        self.expanded = visible
        self.btn_toggle.setText("-" if visible else "+")
        if visible:
            self.setMaximumHeight(16777215)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        else:
            self.setMaximumHeight(self.header_widget.sizeHint().height() + 4)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.updateGeometry()
        self.toggled.emit()


class V2GridDetachedDialog(QDialog):
    """Phase 12 — pop-out window sharing the main v2 grid's model.

    A second :class:`Grid` widget is bound to the *same* QAbstractTableModel
    as the embedded grid, so edits propagate live without any extra
    synchronization layer. Selection is local to this dialog.
    """

    def __init__(self, parent_window):
        super().__init__(parent_window)
        self.parent_window = parent_window
        self.setWindowTitle("动态成本数据 - 独立窗口")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.resize(1400, 820)
        self.setMinimumSize(900, 560)
        self.setWindowModality(Qt.WindowModality.NonModal)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(4)

        hint = QLabel(
            "提示：此窗口与主窗口同步显示同一份数据，所有编辑会实时联动。"
        )
        hint.setStyleSheet(
            "color:#5f6368;background:#f1f3f4;border-radius:4px;padding:4px 8px;"
        )
        layout.addWidget(hint)

        try:
            from lark_pro.views.grid import Grid
            self.grid = Grid(
                dropdown_provider=getattr(parent_window, "_dropdown_options", None),
                parent=self,
            )
            # Reuse the same row/column payload through Grid's public API so
            # headers, spans, hidden columns, and frozen panes stay aligned.
            src_model = parent_window._v2_dyn_grid.grid_model()
            self.grid.set_view_mode(
                parent_window._v2_view_mode,
                hidden_keys=getattr(parent_window, "_v2_hidden_keys", set()),
            )
            self.grid.set_rows(src_model.rows())
            try:
                self.grid.set_frozen_count(parent_window._v2_dyn_grid.frozen_count())
            except Exception:
                pass
            try:
                self.grid.contextRequest.connect(parent_window._v2_grid_context_stub)
            except Exception:
                pass
            try:
                self.grid.rowDoubleClicked.connect(parent_window._v2_on_row_double_clicked)
            except Exception:
                pass
            layout.addWidget(self.grid, 1)

            def _open_local_search(self=self):
                sd = getattr(self, "_search_dialog", None)
                if sd is None:
                    sd = SearchDialog(self, target_grid=self.grid)
                    self._search_dialog = sd
                sd.show()
                sd.raise_()
                sd.activateWindow()

            QShortcut(QKeySequence("Ctrl+F"), self, _open_local_search)
        except Exception as e:
            err = QLabel(f"打开独立网格失败：{e}")
            err.setStyleSheet("color:#d93025;")
            layout.addWidget(err)


class TableViewerDialog(QDialog):
    def __init__(self, parent_window):
        super().__init__(parent_window)
        self.parent_window = parent_window
        self.auto_row_height = False
        self.setWindowTitle("数据展示栏 - 单独查看")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.resize(1400, 820)
        self.setMinimumSize(900, 560)
        self.setWindowModality(Qt.WindowModality.NonModal)

        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        self.btn_auto_height = QPushButton("自动调整行高")
        self.btn_reset_height = QPushButton("还原行高")
        self.lbl_hint = QLabel("提示：双击链接列可打开链接；窗口可自由放大缩小。")
        toolbar.addWidget(self.btn_auto_height)
        toolbar.addWidget(self.btn_reset_height)
        toolbar.addWidget(self.lbl_hint)
        toolbar.addStretch()
        layout.addLayout(toolbar)

        # Item 11: filter-status chip — keeps the detached window aware of
        # the current filter state even though the main window's combo
        # filter panel is hidden. Updated whenever the parent re-filters.
        self.lbl_filter_chip = QLabel("筛选概要：(等待筛选)")
        self.lbl_filter_chip.setWordWrap(True)
        self.lbl_filter_chip.setStyleSheet(
            "background:#fff8e1;border:1px solid #ffe082;border-radius:6px;"
            "padding:4px 8px;color:#bf360c;font-weight:bold;"
        )
        layout.addWidget(self.lbl_filter_chip)
        # Refresh the chip text now and again whenever the main window's
        # update_data_stats refreshes (it sets parent_window.lbl_summary).
        self._refresh_filter_chip()
        if hasattr(parent_window, "lbl_summary"):
            parent_window.lbl_summary.installEventFilter(self)

        self.table = QTableView()
        self.table.setModel(parent_window.table_model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSortingEnabled(False)
        self.table.setAlternatingRowColors(True)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().sectionClicked.connect(lambda section: parent_window.show_header_menu(section, self.table))
        self.table.doubleClicked.connect(parent_window.handle_table_double_click)
        self.table.customContextMenuRequested.connect(lambda pos: parent_window.show_table_context_menu(pos, self.table))
        self.table.selectionModel().selectionChanged.connect(self.update_selection_stats)
        layout.addWidget(self.table, 1)
        self.lbl_selection_stats = QLabel("选区：金额数量0 合计0.00 平均0.00 最小0.00 最大0.00")
        self.lbl_selection_stats.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.lbl_selection_stats.setStyleSheet("font-size: 13px; font-weight: bold; color: #188038; padding: 4px;")
        layout.addWidget(self.lbl_selection_stats)

        self.btn_auto_height.clicked.connect(self.apply_auto_row_height)
        self.btn_reset_height.clicked.connect(self.reset_row_height)
        QShortcut(QKeySequence.StandardKey.Copy, self.table, self.copy_selection)
        self.update_selection_stats()

    def apply_auto_row_height(self):
        self.table.setWordWrap(True)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.resizeRowsToContents()
        self.auto_row_height = True

    def reset_row_height(self):
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.verticalHeader().setDefaultSectionSize(28)
        for row in range(self.table.model().rowCount()):
            self.table.setRowHeight(row, 28)
        self.auto_row_height = False

    def refresh_row_height(self):
        if self.auto_row_height:
            self.apply_auto_row_height()

    def copy_selection(self):
        self.parent_window.copy_selection_from_table(self.table)

    def update_selection_stats(self):
        self.lbl_selection_stats.setText(self.parent_window.selection_stats_text(self.table))

    def _refresh_filter_chip(self):
        try:
            txt = self.parent_window.lbl_summary.text()
        except Exception:
            txt = ""
        if txt:
            self.lbl_filter_chip.setText(f"筛选概要：{txt}")

    def eventFilter(self, obj, event):
        try:
            if hasattr(self.parent_window, "lbl_summary") and obj is self.parent_window.lbl_summary:
                self._refresh_filter_chip()
        except Exception:
            pass
        return False


class LarkProLoadWorker(QThread):
    """v2 workbook loader. Runs ``lark_pro.loader.load_total_sheet`` plus
    ``load_cost_codes`` / ``load_projects`` off the UI thread and emits the
    populated lark_pro state when done. The legacy ``self.all_records`` list of
    dicts is rebuilt from the new Record objects by the receiver via
    ``MainWindow._record_to_legacy_dict``.
    """

    loaded = pyqtSignal(str, object, object, object, object, list)  # path, records, cost_codes, projects, vendors, warnings
    failed = pyqtSignal(str)

    def __init__(self, path, script_dir, db):
        super().__init__()
        self.path = path
        self.script_dir = script_dir
        self.db = db

    def run(self):
        try:
            from lark_pro.loader import load_total_sheet
            from lark_pro.cost_code import load_cost_codes
            from lark_pro.project_map import load_projects, load_vendors

            result = load_total_sheet(self.path, db=self.db)
            cost_codes = load_cost_codes(self.script_dir)
            projects = load_projects(self.path, self.script_dir)
            vendors = load_vendors(self.path, self.script_dir)
            self.loaded.emit(self.path, result.records, cost_codes, projects, vendors, list(result.header_warnings))
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.failed.emit(str(e))


class WorkbookRecalculateWorker(QThread):
    succeeded = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, path):
        super().__init__()
        self.path = path

    def run(self):
        lock_acquired = False
        app = None
        wb = None
        try:
            lock_acquired = EXCEL_WRITE_LOCK.acquire(timeout=600)
            if not lock_acquired:
                raise RuntimeError("等待 Excel 写入锁超时，请稍后重试。")
            import xlwings as xw  # type: ignore[import-not-found]
            app = xw.App(visible=False, add_book=False)
            app.display_alerts = False
            app.screen_updating = False
            try:
                app.api.DisplayAlerts = False
                app.api.EnableEvents = False
                app.api.AskToUpdateLinks = False
                app.api.AutomationSecurity = 1
                app.api.Interactive = False
            except Exception:
                pass
            wb = app.books.open(self.path, update_links=False, read_only=False)
            for sh in wb.sheets:
                try:
                    sh.api.Visible = -1
                    sh.api.Rows.Hidden = False
                    sh.api.Columns.Hidden = False
                except Exception:
                    pass
            try:
                wb.api.Application.CalculateFullRebuild()
            except Exception:
                wb.api.Application.Calculate()
            try:
                wb.api.Application.CalculateUntilAsyncQueriesDone()
            except Exception:
                pass
            wb.api.Application.DisplayAlerts = False
            wb.api.Save()
            wb.api.Saved = True
            wb.api.Close(SaveChanges=False)
            wb = None
            self.succeeded.emit(self.path)
        except Exception as e:
            self.failed.emit(str(e))
        finally:
            if wb:
                try:
                    wb.api.Saved = True
                    wb.api.Close(SaveChanges=False)
                except Exception:
                    pass
            if app:
                try:
                    app.api.Interactive = True
                    app.quit()
                except Exception:
                    try:
                        app.kill()
                    except Exception:
                        pass
            if lock_acquired:
                EXCEL_WRITE_LOCK.release()


class SplitPrecomputeWorker(QThread):
    """Phase 1.5 — bulk auto-split + persist to SQLite off the UI thread.

    Inputs:
        records         : iterable of lark_pro.schema.Record
        engine          : lark_pro.split_engine.SplitEngine (mutable; rows
                          are written into it directly)
        cache_service   : lark_pro.services.split_cache.SplitCacheService
        excel_path      : workbook path (used for fingerprint metadata)
        fingerprint     : pre-computed fingerprint to persist together with
                          the rows
        batch_size      : how often progress is emitted

    Signals:
        progress(done, total, message)  — for QProgressDialog wiring
        finished_ok(record_count, row_count)
        failed(error_text)
    """

    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(int, int)
    failed = pyqtSignal(str)

    def __init__(self, records, engine, cache_service, excel_path, fingerprint,
                 batch_size=200, parent=None):
        super().__init__(parent)
        self._records = list(records or [])
        self._engine = engine
        self._cache = cache_service
        self._excel_path = excel_path
        self._fingerprint = fingerprint
        self._batch_size = max(1, int(batch_size))
        self._abort = False

    def request_abort(self):
        self._abort = True

    def run(self):
        try:
            total = len(self._records)
            if total == 0:
                self.finished_ok.emit(0, 0)
                return

            # First pass — auto_split with progress emission every batch_size
            for i, rec in enumerate(self._records, 1):
                if self._abort:
                    self.failed.emit("用户取消")
                    return
                try:
                    self._engine.auto_split(rec)
                except Exception as inner:
                    # One bad record must not halt the whole precompute;
                    # log and continue. The row will be missing from the
                    # cache so the next launch will retry it.
                    print(f"auto_split failed for record_id={rec.record_id}: {inner}")
                if i % self._batch_size == 0 or i == total:
                    self.progress.emit(
                        i, total, f"正在拆分 {i:,} / {total:,}"
                    )

            # Second pass — persist
            self.progress.emit(total, total, "正在写入缓存数据库…")
            row_count = self._cache.store_all(
                self._excel_path, self._fingerprint, self._engine
            )
            self.finished_ok.emit(len(self._engine.rows_by_record), row_count)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.failed.emit(str(e))


class AIAnalyzeWorker(QThread):
    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(
        self,
        provider_config,
        row_payloads,
        options_config,
        cost_code_reference="",
        project_reference="",
        parent=None,
    ):
        super().__init__(parent)
        self.provider_config = dict(provider_config or {})
        self.row_payloads = list(row_payloads or [])
        self.options_config = dict(options_config or {})
        self.cost_code_reference = cost_code_reference or ""
        self.project_reference = project_reference or ""
        self._abort = False

    def request_abort(self):
        self._abort = True

    def run(self):
        try:
            from lark_pro.services.ai import (
                AIAnalysisOptions,
                analyze_row_text,
                build_provider,
                parse_analysis_response,
            )
            options = AIAnalysisOptions(
                tasks=list(self.options_config.get("tasks") or []),
                preset=str(self.options_config.get("preset") or "quick_check"),
                batch_enabled=bool(self.options_config.get("batch_enabled")),
                batch_mode=str(self.options_config.get("batch_mode") or "auto"),
                include_attachments=bool(self.options_config.get("include_attachments")),
                max_rows=int(self.options_config.get("max_rows") or 200),
            )
            provider = build_provider(
                str(self.provider_config.get("provider") or "openai"),
                model=str(self.provider_config.get("model") or "") or None,
                base_url=str(self.provider_config.get("base_url") or "") or None,
            )
            if provider is None:
                raise RuntimeError("AI Provider 未配置或 API Key 不可用。")

            total = len(self.row_payloads)
            results = []
            for i, payload in enumerate(self.row_payloads, 1):
                if self._abort:
                    self.failed.emit("用户取消")
                    return
                self.progress.emit(i - 1, total, f"正在分析 {i}/{total}")
                try:
                    raw = analyze_row_text(
                        provider,
                        payload,
                        cost_code_reference=self.cost_code_reference,
                        project_reference=self.project_reference,
                        options=options,
                    )
                    result = parse_analysis_response(raw, payload)
                    result["ok"] = True
                    results.append(result)
                except Exception as row_error:
                    results.append({
                        "ok": False,
                        "row_id": str(payload.get("row_id", "")),
                        "record_key": str(payload.get("record_key", "")),
                        "analysis": "",
                        "suggestions": [],
                        "error": str(row_error),
                    })
                self.progress.emit(i, total, f"已完成 {i}/{total}")
            self.finished_ok.emit(results)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.failed.emit(str(e))


class DataSourceImportWorker(QThread):
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        mode,
        value,
        db,
        *,
        source_key="scope.dynamic_cost",
        app_id="",
        app_secret="",
        valid_cost_codes=None,
        parent=None,
    ):
        super().__init__(parent)
        self.mode = mode
        self.value = value
        self.db = db
        self.source_key = source_key
        self.app_id = app_id
        self.app_secret = app_secret
        self.valid_cost_codes = set(valid_cost_codes or ())

    def run(self):
        try:
            from lark_pro.services.data_sources import (
                import_external_cost_file,
                import_external_cost_from_feishu,
            )
            if self.mode == "file":
                report = import_external_cost_file(
                    self.value,
                    self.db,
                    source_key=self.source_key,
                    valid_cost_codes=self.valid_cost_codes,
                )
            elif self.mode == "feishu":
                report = import_external_cost_from_feishu(
                    self.value,
                    self.db,
                    source_key=self.source_key,
                    app_id=self.app_id,
                    app_secret=self.app_secret,
                    valid_cost_codes=self.valid_cost_codes,
                )
            else:
                raise RuntimeError(f"未知数据源导入模式: {self.mode}")
            if report.errors:
                self.failed.emit("\n".join(report.errors[:20]))
                return
            self.finished_ok.emit(report)
        except BaseException as e:
            import traceback
            traceback.print_exc()
            self.failed.emit(str(e))


class TranslationWorker(QThread):
    finished_ok = pyqtSignal(str, str, int)
    failed = pyqtSignal(str)

    def __init__(self, items, db=None, *, timeout_seconds=15, parent=None):
        super().__init__(parent)
        self.items = list(items or [])
        self.db = db
        self.timeout_seconds = max(1, int(timeout_seconds or 15))
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        self.requestInterruption()

    def run(self):
        import concurrent.futures
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(self._translate_impl)
        try:
            translated, source_text = future.result(timeout=self.timeout_seconds)
            if self._cancelled or self.isInterruptionRequested():
                return
            self.finished_ok.emit(translated, source_text, len(self.items))
        except concurrent.futures.TimeoutError:
            self._cancelled = True
            future.cancel()
            self.failed.emit("翻译请求超过 15 秒，已强制终止。")
        except BaseException as e:
            try:
                from lark_pro.services.translate import TranslationUnavailable
            except Exception:
                TranslationUnavailable = RuntimeError
            if not isinstance(e, TranslationUnavailable):
                import traceback
                traceback.print_exc()
            self.failed.emit(str(e))
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def _translate_impl(self):
        from lark_pro.services.translate import translate_text as _ts_translate

        items = [(row, label, clean_text(text)) for row, label, text in self.items if clean_text(text)]
        if len(items) == 1:
            text = items[0][2]
        else:
            text = "\n\n".join(
                f"[{idx}] 第{row}行 / {label}\n{text}"
                for idx, (row, label, text) in enumerate(items, 1)
            )
        if self._cancelled or self.isInterruptionRequested():
            raise RuntimeError("用户取消")
        # Keep 【原因】/【明细】/【归属】 in one request so network latency does
        # not multiply across segments, and the model sees the full context.
        result = _ts_translate(text, db=self.db, src="auto", dst="zh", timeout=self.timeout_seconds)
        translated = result.text
        return translated, text


class CellEditCommand(QUndoCommand):
    """Single-cell edit command for the v2 grid (item 9 — undo/redo).

    Persists the new value through ``CellStateDAO`` with source='user' and
    asks the parent ``MainWindow`` to refresh the grid row. ``undo()`` writes
    the original value back the same way so a Ctrl+Z fully reverses the edit.
    """

    def __init__(self, window, record_id, col_key, old_value, new_value, row_id=None):
        super().__init__(f"编辑 {col_key}")
        self.window = window
        self.record_id = int(record_id)
        self.row_id = row_id
        self.col_key = col_key
        self.old_value = "" if old_value is None else str(old_value)
        self.new_value = "" if new_value is None else str(new_value)

    def redo(self):
        self.window._v2_write_cell(
            self.record_id, self.col_key, self.new_value,
            row_id=self.row_id, old_value=self.old_value,
        )

    def undo(self):
        self.window._v2_write_cell(
            self.record_id, self.col_key, self.old_value,
            row_id=self.row_id, old_value=self.new_value,
        )


class MainWindow(QMainWindow):
    NO_DOOR_VALUE = "__NO_DOOR__"

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Lark&Ramp数据中心")
        self.resize(1600, 900)
        self.setMinimumSize(980, 620)
        self.save_dir = ""
        self.excel_path = ""
        self.all_records = []
        self.filtered_records = []
        self.task_list = []
        self.active_tasks_by_row = {}
        self.failed_task_list = []
        self.worker = None
        self.excel_worker = None
        self.lark_refresh_worker = None
        self.ramp_refresh_worker = None
        self.lark_refresh_active = False
        self.ramp_refresh_active = False
        self.source_refresh_workers = {}
        self.refresh_pending = set()
        self.refresh_results = {}
        self.refresh_reload_timer = None
        self.source_meta = {}
        self.pending_lark_sources = []
        self.defer_excel_calculation_for_batch = False
        self.recalculate_worker = None
        self.download_active = False
        self.refresh_failures = []
        self.refresh_successes = []
        self.download_start_time = 0
        self.auto_retries_current = 0
        # Item 16: retry up to 4 times with exponential back-off.
        self.MAX_AUTO_RETRIES = 4
        self.AUTO_RETRY_DELAYS_MS = [5000, 15000, 60000, 300000]
        self.column_filters = {}
        self.search_dialog = None
        self.pending_combo_refresh = False
        self.filter_timer = None
        self.detached_table_window = None
        self.auto_row_height_enabled = False
        self.group_by_cost_code = False
        self.silent_excel_load = False
        self.resetting_filters = False
        self.sort_columns = []
        # v2 wiring: initialise lark_pro SQLite + auto-cache + cost-code +
        # project indices lazily on first call to ensure_lark_pro().
        self._lark_pro_db = None
        self._lark_pro_cache = None
        self._lark_pro_cost_codes = None
        self._lark_pro_projects = None
        self._lark_pro_vendors = None
        self._lark_pro_split_engine = None
        # Batch A v2 grid state.
        self._lark_pro_records = []                # List[Record] from lark_pro.loader
        self._lark_pro_load_worker = None          # active LarkProLoadWorker, if any
        self._v2_filtered_ids = None               # Optional[Set[int]] from _v2_apply_filters
        self._v2_hidden_keys = {"adjustment_log"}  # column keys hidden in the grid
        self._v2_view_mode = None                  # ViewMode.CONTRACT once Grid is built
        self._v2_undo_stack = None                 # QUndoStack created in initUI
        self._v2_silent_undo = False               # guard while undo/redo writes
        self._v2_dyn_grid = None                   # the new Grid widget (when USE_NEW_GRID)
        self._v2_project_filter = None             # ProjectFilterWidget instance
        self._v2_top_toolbar = None                # lark_pro TopToolbar
        self._v2_combo_panel = None                # lark_pro ComboFilterPanel
        self._v2_hide_split_rows = True            # 默认隐藏被拆分父行
        self._v2_flow_group_by_cost_code = True    # 流程视角专属：按动态成本 Cost Code 展示
        self._v2_metric_mode = "unit_price"        # 指标分析：unit_price / area
        self._v2_download_status_by_record = {}    # record_id -> v2 download status dict
        self._v2_last_project_filter_signature = None
        self._v2_hidden_keys_by_mode = {}
        self._v2_frozen_count_by_mode = {}
        self._v2_header_filters_by_mode = {}
        self._v2_header_sorts_by_mode = {}
        self._v2_collapsed_groups_by_mode = {}
        # 多项目矩阵视角:每个视角(value)记录已展开的项目名称集合。
        self._v2_matrix_expanded_by_mode = {}
        # 用户对每个视角是否手动关闭矩阵(True=不进入矩阵,即使条件满足)。
        self._v2_matrix_disabled_by_mode = {}
        # 用户为每个视角自定义的"展开态明细列"key 列表;空 / 未设 → 走默认值。
        self._v2_matrix_detail_keys_by_mode = {}
        self._v2_grid_header_filters = {}
        self._v2_grid_header_sorts = {}
        self._v2_project_alias_version = 0
        self._v2_project_drilldown_key = ""
        self._v2_suppress_project_default_view = False
        self._v2_summary_drilldown_active = False
        self._v2_summary_drilldown_record_ids: set = set()
        self._v2_summary_drilldown_label = ""
        self._v2_summary_flow_types = {
            "Speed Lark", "Ramp", "Payment - Project Expense (Hard Cost)"
        }
        self._v2_summary_statuses = {"Approved", "Under Review", "Ramp"}
        self._v2_summary_project_filter = None
        self._v2_cost_summary_cache = None
        self._v2_perf_enabled = True
        self._v2_refresh_input_cache = {}
        self._v2_contracts_by_row_cache = None
        self._v2_db_generation = 0
        self._v2_pending_active_filters_payload = None
        self._v2_active_filter_persist_timer = QTimer(self)
        self._v2_active_filter_persist_timer.setSingleShot(True)
        self._v2_active_filter_persist_timer.setInterval(600)
        self._v2_active_filter_persist_timer.timeout.connect(self._v2_flush_active_filters)
        self._v2_rb_cost_code = None
        self._v2_rb_contract = None
        # Phase 1.5 — split cache + precompute worker
        self._lark_pro_split_cache = None           # SplitCacheService
        self._split_precompute_worker = None        # SplitPrecomputeWorker, if running
        self._split_progress_dialog = None          # QProgressDialog, if shown
        self._lark_pro_split_fingerprint = ""       # current workbook fingerprint for lazy cache writes
        self._v2_ai_worker = None                   # AIAnalyzeWorker, if running
        self._v2_ai_progress_dialog = None          # QProgressDialog, if shown
        self._v2_ai_last_results = []               # last AI analysis response payloads
        self._data_source_import_worker = None      # DataSourceImportWorker, if running
        self._data_source_import_progress = None    # QProgressDialog, if shown
        self._translation_worker = None             # TranslationWorker, if running
        self._translation_progress = None           # QProgressDialog, if shown
        # Phase 7.2 — once-only flag for applying default combo conditions
        # (流程类型 + 流程状态) on the first workbook load.
        self._v2_combo_defaults_applied = False
        # 项目1.3 — auto-resolve project addresses 输出。
        self._lark_pro_unmatched_addrs = []
        self._lark_pro_ambiguous_addrs = []
        self.initUI()
        self.apply_branding()
        QTimer.singleShot(0, self.ensure_lark_pro)
        QTimer.singleShot(0, self.ask_initial_lark_refresh)

    def _v2_perf(self, label: str, start: float, **fields) -> None:
        if not getattr(self, "_v2_perf_enabled", False):
            return
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        detail = " ".join(f"{k}={v}" for k, v in fields.items())
        print(f"[perf] {label} {elapsed_ms:.1f}ms" + (f" {detail}" if detail else ""))

    def _v2_mark_db_dirty(self, *, refresh_inputs: bool = True, contracts: bool = True) -> None:
        self._v2_db_generation = int(getattr(self, "_v2_db_generation", 0)) + 1
        if refresh_inputs:
            self._v2_refresh_input_cache = {}
        if contracts:
            self._v2_contracts_by_row_cache = None
        self._v2_cost_summary_cache = None
        cache = getattr(self, "_lark_pro_cache", None)
        if cache is not None and hasattr(cache, "mark_dirty"):
            try:
                cache.mark_dirty()
            except Exception as e:
                print(f"mark auto-cache dirty warning: {e}")

    def _v2_cached_refresh_input(self, key: str, loader):
        cache = getattr(self, "_v2_refresh_input_cache", None)
        if cache is None:
            cache = {}
            self._v2_refresh_input_cache = cache
        gen = int(getattr(self, "_v2_db_generation", 0))
        hit = cache.get(key)
        if hit is not None and hit[0] == gen:
            return hit[1]
        start = time.perf_counter()
        value = loader()
        cache[key] = (gen, value)
        self._v2_perf(f"refresh_input.{key}", start)
        return value

    def ensure_lark_pro(self):
        """Initialise the lark_pro package state on first use (item 10 + 14)."""
        if self._lark_pro_db is not None:
            return
        try:
            from lark_pro.db import default_db_path, open_db
            from lark_pro.services.cache import AutoCacheService
            db_path = default_db_path(self.script_dir())
            self._lark_pro_db = open_db(db_path)
            self._lark_pro_cache = AutoCacheService(self.script_dir(), self._lark_pro_db, parent=self)
            # Offer crash-recovery prompt if last run was unclean.
            snap = self._lark_pro_cache.offer_recovery()
            if snap:
                reply = QMessageBox.question(
                    self,
                    "上次启动异常",
                    f"检测到上次运行未正常退出。\n\n是否查看自动缓存快照：\n{os.path.basename(snap.path)}",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    os.startfile(os.path.dirname(snap.path))
            self._lark_pro_cache.start()
            # Phase 1.5 — persistent split-row cache service.
            try:
                from lark_pro.services.split_cache import SplitCacheService
                self._lark_pro_split_cache = SplitCacheService(self._lark_pro_db)
            except Exception as e:
                print(f"SplitCacheService init warning: {e}")
                self._lark_pro_split_cache = None
            # Restore persisted view prefs (Batch B4).
            try:
                hidden_by_mode = self._lark_pro_cache.get_user_pref("hidden_columns_by_mode", None)
                if isinstance(hidden_by_mode, dict):
                    self._v2_hidden_keys_by_mode = {
                        str(k): set(v or []) for k, v in hidden_by_mode.items()
                    }
                    self._v2_hidden_keys = set(
                        self._v2_hidden_keys_by_mode.get("flow", self._v2_hidden_keys)
                    )
                else:
                    hidden = self._lark_pro_cache.get_user_pref("hidden_columns", None)
                    if isinstance(hidden, list):
                        self._v2_hidden_keys = set(hidden)
            except Exception as e:
                print(f"restore hidden_columns failed: {e}")
            try:
                frozen_by_mode = self._lark_pro_cache.get_user_pref("frozen_columns_by_mode", None)
                if isinstance(frozen_by_mode, dict):
                    self._v2_frozen_count_by_mode = {
                        str(k): max(0, int(v or 0)) for k, v in frozen_by_mode.items()
                    }
            except Exception as e:
                print(f"restore frozen_columns_by_mode failed: {e}")
            try:
                collapsed_by_mode = self._lark_pro_cache.get_user_pref("collapsed_groups_by_mode", None)
                if isinstance(collapsed_by_mode, dict):
                    self._v2_collapsed_groups_by_mode = {
                        str(k): set(v or []) for k, v in collapsed_by_mode.items()
                    }
            except Exception as e:
                print(f"restore collapsed_groups_by_mode failed: {e}")
            self._load_source_meta()
        except Exception as e:
            print(f"lark_pro init warning: {e}")
        # Pre-load the cost-code index so the cost-code dropdown is populated
        # before the first workbook even loads (cheap, file lives next to the
        # script).
        try:
            from lark_pro.cost_code import load_cost_codes
            if self._lark_pro_cost_codes is None:
                self._lark_pro_cost_codes = load_cost_codes(self.script_dir())
        except Exception as e:
            print(f"cost_code preload warning: {e}")

    def _load_source_meta(self):
        self.source_meta = {}
        if self._lark_pro_db is None:
            return {}
        try:
            from lark_pro.db import DataSourceMetaDAO
            self.source_meta = DataSourceMetaDAO(self._lark_pro_db).all()
        except Exception as e:
            print(f"load source meta warning: {e}")
            self.source_meta = {}
        self._update_source_meta_label()
        return self.source_meta

    def _set_source_meta(self, source_key, *, status, detail="", excel_path=""):
        if self._lark_pro_db is None:
            return
        try:
            from lark_pro.db import DataSourceMetaDAO
            DataSourceMetaDAO(self._lark_pro_db).set(
                source_key,
                status=status,
                detail=detail,
                excel_path=excel_path,
            )
            self._load_source_meta()
        except Exception as e:
            print(f"set source meta warning: {e}")

    def _format_source_meta_text(self):
        self._load_source_meta()
        parts = []
        for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK, SOURCE_RAMP, "scope.dynamic_cost"):
            meta = self.source_meta.get(key) or {}
            ts = meta.get("updated_at")
            if ts:
                label = SOURCE_LABELS.get(key, key)
                parts.append(f"{label}: {datetime.fromtimestamp(float(ts)).strftime('%Y-%m-%d %H:%M')}")
        return " | ".join(parts)

    def _update_source_meta_label(self):
        label = getattr(self, "lbl_source_meta_status", None)
        if label is None:
            return
        parts = []
        for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK, SOURCE_RAMP, "scope.dynamic_cost"):
            meta = self.source_meta.get(key) or {}
            ts = meta.get("updated_at")
            if ts:
                parts.append(f"{SOURCE_LABELS.get(key, key)} {datetime.fromtimestamp(float(ts)).strftime('%m-%d %H:%M')}")
        label.setText("上次更新：" + (" | ".join(parts) if parts else "暂无记录"))

    def closeEvent(self, event):
        try:
            self._v2_flush_active_filters()
            if self._lark_pro_cache is not None:
                self._lark_pro_cache.snapshot()
                self._lark_pro_cache.stop()
        except Exception:
            pass
        super().closeEvent(event)

    def script_dir(self):
        return resolve_script_dir()

    def ask_initial_lark_refresh(self):
        """Startup data-refresh prompt (Batch B2: lark_pro.StartupDialog)."""
        if USE_NEW_GRID:
            try:
                from lark_pro.views.startup_dialog import StartupDialog
                dlg = StartupDialog(self, cloud_enabled=False, source_meta=self._load_source_meta())
                if dlg.exec() == QDialog.DialogCode.Accepted:
                    sel = set(dlg.selected())
                    selected_sources = sel & {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK, SOURCE_RAMP, SOURCE_PROJECT}
                    if selected_sources:
                        self.start_lark_data_refresh(sources=selected_sources)
                    else:
                        self.load_default_excel(startup=True)
                else:
                    self.load_default_excel(startup=True)
                return
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"StartupDialog failed, falling back to QMessageBox: {e}")
        # Legacy fallback (kept for USE_NEW_GRID=False or any import failure).
        box = QMessageBox(self)
        box.setWindowTitle("获取最新 Lark/Ramp 数据")
        box.setText("请选择程序启动时要更新的数据源：")
        box.setInformativeText("如果暂时只调试 Ramp，可以选择“只更新 Ramp”。")
        btn_lark = box.addButton("只更新 Lark", QMessageBox.ButtonRole.AcceptRole)
        btn_ramp = box.addButton("只更新 Ramp", QMessageBox.ButtonRole.AcceptRole)
        btn_both = box.addButton("都更新", QMessageBox.ButtonRole.AcceptRole)
        btn_skip = box.addButton("暂不更新", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_ramp)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_lark:
            self.start_lark_data_refresh(update_lark=True, update_ramp=False)
        elif clicked == btn_ramp:
            self.start_lark_data_refresh(update_lark=False, update_ramp=True)
        elif clicked == btn_both:
            self.start_lark_data_refresh(update_lark=True, update_ramp=True)
        else:
            self.load_default_excel(startup=True)

    def ask_manual_data_refresh(self):
        """Manual data-refresh prompt (Batch B2: lark_pro.StartupDialog)."""
        if USE_NEW_GRID:
            try:
                from lark_pro.views.startup_dialog import StartupDialog
                dlg = StartupDialog(self, cloud_enabled=False, source_meta=self._load_source_meta())
                dlg.setWindowTitle("更新 Lark/Ramp 数据源")
                if dlg.exec() == QDialog.DialogCode.Accepted:
                    sel = set(dlg.selected())
                    selected_sources = sel & {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK, SOURCE_RAMP, SOURCE_PROJECT}
                    if selected_sources:
                        self.start_lark_data_refresh(sources=selected_sources)
                return
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"StartupDialog (manual) failed, fallback: {e}")
        # Legacy fallback.
        box = QMessageBox(self)
        box.setWindowTitle("更新 Lark/Ramp 数据源")
        box.setText("请选择要更新的数据源：")
        box.setInformativeText("更新完成后会自动读取同目录的 Lark&Ramp.xlsm。")
        btn_lark = box.addButton("只更新 Lark", QMessageBox.ButtonRole.AcceptRole)
        btn_ramp = box.addButton("只更新 Ramp", QMessageBox.ButtonRole.AcceptRole)
        btn_both = box.addButton("都更新", QMessageBox.ButtonRole.AcceptRole)
        btn_skip = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_ramp)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_lark:
            self.start_lark_data_refresh(update_lark=True, update_ramp=False)
        elif clicked == btn_ramp:
            self.start_lark_data_refresh(update_lark=False, update_ramp=True)
        elif clicked == btn_both:
            self.start_lark_data_refresh(update_lark=True, update_ramp=True)

    def initUI(self):
        # Item 20: tighter paddings/spacings, more vertical real-estate for the grid.
        self.setStyleSheet("""
            QMainWindow { background: #f3f3f3; }
            QGroupBox { border: 1px solid #d0d7de; border-radius: 6px; margin-top: 4px; padding: 6px 8px; background: #ffffff; }
            QPushButton { padding: 4px 10px; border-radius: 4px; background: #ffffff; border: 1px solid #d0d7de; color: #24292f; }
            QPushButton:hover { background: #e9eef6; border-color: #b7c2cf; }
            QPushButton:pressed { background: #d9e8fb; }
            QPushButton:disabled { color: #8c959f; background: #f6f8fa; border-color: #d8dee4; }
            QToolButton { padding: 4px 10px; border-radius: 4px; color: #24292f; }
            QToolButton:hover { background: #e9eef6; }
            QToolButton:checked { background: #dff0e6; color: #107c41; border: 1px solid #107c41; }
            QLineEdit, QComboBox, QDateEdit { padding: 4px 6px; border: 1px solid #d0d7de; border-radius: 4px; background: white; selection-background-color: #c6e0b4; }
            QLineEdit:focus, QComboBox:focus, QDateEdit:focus { border: 1px solid #107c41; }
            QMenu { background: #ffffff; border: 1px solid #d0d7de; padding: 4px; }
            QMenu::item { padding: 6px 28px 6px 24px; border-radius: 3px; }
            QMenu::item:selected { background: #e9eef6; color: #24292f; }
            QMenu::separator { height: 1px; background: #eaeef2; margin: 4px 6px; }
            QTableView { background: white; gridline-color: #d9d9d9; selection-background-color: #c6e0b4; selection-color: #111111; }
            QHeaderView::section { background: #f8f9fa; border: 1px solid #d9d9d9; padding: 3px 6px; }
            QTabWidget::pane { border: 1px solid #d0d7de; border-radius: 4px; background: #ffffff; }
            QTabBar::tab { padding: 6px 14px; margin-right: 1px; border: none; background: transparent; color: #24292f; }
            QTabBar::tab:hover { background: #e9eef6; border-radius: 4px; }
            QTabBar::tab:selected { background: #ffffff; color: #107c41; border-bottom: 2px solid #107c41; font-weight: bold; }
            QLabel { padding: 0px; }
        """)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(4)

        # Batch B1: lark_pro TopToolbar with the 4 dropdown buttons + view
        # toggle + undo/redo + columns dialog + hide-splits + AI / translate.
        # Inserted above the legacy status row so users see all primary
        # actions in one place.
        if USE_NEW_GRID:
            try:
                from lark_pro.views.toolbar import TopToolbar
                self._v2_top_toolbar = TopToolbar(self, show_view_buttons=False)
                self._v2_top_toolbar.triggered.connect(self._v2_on_toolbar_action)
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"TopToolbar init failed: {e}")
                self._v2_top_toolbar = None
        else:
            self._v2_top_toolbar = None

        top = QHBoxLayout()
        self.btn_auto_excel = QPushButton("自动读取 Lark&Ramp动态数据")
        self.btn_refresh_lark_data = QPushButton("从 Lark/Ramp 更新数据源")
        self.btn_select_excel = QPushButton("选择 Excel 文件")
        self.btn_excel_help = QPushButton("格式说明")
        self.btn_info = QPushButton("软件信息")
        self.lbl_excel_status = QLabel("尚未导入 Excel")
        self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
        self.lbl_source_meta_status = QLabel("上次更新：暂无记录")
        self.lbl_source_meta_status.setStyleSheet("color: #5f6368;")
        self.lbl_lark_refresh_status = QLabel("Lark: 空闲")
        self.lbl_lark_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
        self.lbl_speed_refresh_status = QLabel("Speed: 空闲")
        self.lbl_speed_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
        self.speed_refresh_progress = QProgressBar()
        self.speed_refresh_progress.setRange(0, 100)
        self.speed_refresh_progress.setValue(0)
        self.speed_refresh_progress.setTextVisible(True)
        self.speed_refresh_progress.setFixedWidth(120)
        self.speed_refresh_progress.setVisible(False)
        self.speed_refresh_progress.setStyleSheet(
            "QProgressBar { border: 1px solid #c9d6ea; border-radius: 7px; height: 16px; "
            "background: #eef3fb; text-align: center; color: #174ea6; font-weight: bold; }"
            "QProgressBar::chunk { border-radius: 6px; background: #1a73e8; }"
        )
        self.lbl_payment_refresh_status = QLabel("Payment: 空闲")
        self.lbl_payment_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
        self.payment_refresh_progress = QProgressBar()
        self.payment_refresh_progress.setRange(0, 100)
        self.payment_refresh_progress.setValue(0)
        self.payment_refresh_progress.setTextVisible(True)
        self.payment_refresh_progress.setFixedWidth(120)
        self.payment_refresh_progress.setVisible(False)
        self.payment_refresh_progress.setStyleSheet(
            "QProgressBar { border: 1px solid #c9d6ea; border-radius: 7px; height: 16px; "
            "background: #eef3fb; text-align: center; color: #174ea6; font-weight: bold; }"
            "QProgressBar::chunk { border-radius: 6px; background: #1a73e8; }"
        )
        self.lark_refresh_progress = QProgressBar()
        self.lark_refresh_progress.setRange(0, 100)
        self.lark_refresh_progress.setValue(0)
        self.lark_refresh_progress.setTextVisible(True)
        self.lark_refresh_progress.setFixedWidth(150)
        self.lark_refresh_progress.setVisible(False)
        self.lark_refresh_progress.setStyleSheet(
            "QProgressBar { border: 1px solid #c9d6ea; border-radius: 7px; height: 16px; "
            "background: #eef3fb; text-align: center; color: #174ea6; font-weight: bold; }"
            "QProgressBar::chunk { border-radius: 6px; background: #1a73e8; }"
        )
        self.lbl_ramp_refresh_status = QLabel("Ramp: 空闲")
        self.lbl_ramp_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
        self.btn_ramp_manual_done = QPushButton("已手动发送下载链接，程序继续操作")
        self.btn_ramp_manual_done.setVisible(False)
        self.btn_ramp_manual_done.clicked.connect(self.confirm_ramp_manual_download_link)
        self.ramp_refresh_progress = QProgressBar()
        self.ramp_refresh_progress.setRange(0, 100)
        self.ramp_refresh_progress.setValue(0)
        self.ramp_refresh_progress.setTextVisible(True)
        self.ramp_refresh_progress.setFixedWidth(150)
        self.ramp_refresh_progress.setVisible(False)
        self.ramp_refresh_progress.setStyleSheet(
            "QProgressBar { border: 1px solid #d7c6ea; border-radius: 7px; height: 16px; "
            "background: #f5eefb; text-align: center; color: #6f42c1; font-weight: bold; }"
            "QProgressBar::chunk { border-radius: 6px; background: #8e44ad; }"
        )
        top.addWidget(self.btn_auto_excel)
        top.addWidget(self.btn_refresh_lark_data)
        top.addWidget(self.lbl_excel_status, 1)
        top.addWidget(self.lbl_source_meta_status)
        top.addWidget(self.lbl_lark_refresh_status)
        top.addWidget(self.lark_refresh_progress)
        top.addWidget(self.lbl_speed_refresh_status)
        top.addWidget(self.speed_refresh_progress)
        top.addWidget(self.lbl_payment_refresh_status)
        top.addWidget(self.payment_refresh_progress)
        top.addWidget(self.lbl_ramp_refresh_status)
        top.addWidget(self.btn_ramp_manual_done)
        top.addWidget(self.ramp_refresh_progress)
        top.addWidget(self.btn_info)
        root.addLayout(top)
        if USE_NEW_GRID:
            self._v2_home_view_bar = self._build_v2_home_view_bar()
            root.addWidget(self._v2_home_view_bar, 0)

        self.btn_auto_excel.clicked.connect(self.load_default_excel)
        self.btn_refresh_lark_data.clicked.connect(self.ask_manual_data_refresh)
        self.btn_select_excel.clicked.connect(self.select_excel_file)
        self.btn_excel_help.clicked.connect(self.show_excel_requirements)
        self.btn_info.clicked.connect(self.show_about)

        controls = QWidget()
        self.controls_container = controls
        self.controls_layout = QVBoxLayout(controls)
        self.controls_layout.setContentsMargins(0, 0, 0, 0)
        self.controls_layout.setSpacing(2)
        self._v2_ribbon = None
        if USE_NEW_GRID:
            try:
                from lark_pro.views.ribbon import ExcelRibbon
                self._v2_ribbon = ExcelRibbon(self)
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"ExcelRibbon init failed: {e}")
        self.function_tabs = None
        self.function_panel = None
        if not USE_NEW_GRID or self._v2_ribbon is None:
            self.function_tabs = QTabWidget()
            self.function_tabs.setDocumentMode(True)
            self.function_panel = CollapsiblePanel(
                "功能区：项目+数据源 / 组合筛选 / 下载（点击展开）",
                self.function_tabs,
                self,
                expanded=False,
            )
            self.function_panel.toggled.connect(self.adjust_controls_splitter_height)
            self.controls_layout.addWidget(self.function_panel)
        root.addWidget(controls, 0)

        self.filter_tab = QWidget()
        self.filter_tab_layout = QVBoxLayout(self.filter_tab)
        self.filter_tab_layout.setContentsMargins(8, 8, 8, 8)
        self.filter_tab_layout.setSpacing(8)
        self.combo_tab = QWidget()
        self.combo_tab_layout = QVBoxLayout(self.combo_tab)
        self.combo_tab_layout.setContentsMargins(8, 8, 8, 8)
        self.combo_tab_layout.setSpacing(8)
        self.download_tab = QWidget()
        self.download_tab_layout = QVBoxLayout(self.download_tab)
        self.download_tab_layout.setContentsMargins(8, 8, 8, 8)
        self.download_tab_layout.setSpacing(8)
        # Phase 7.3 — 3 fixed tabs. In the v2 UI these pages are hosted by the
        # Excel-style ribbon; legacy mode keeps the old QTabWidget host.
        if self.function_tabs is not None:
            self.function_tabs.addTab(self.filter_tab, "项目 + 数据源")
            self.function_tabs.addTab(self.combo_tab, "组合筛选")
            self.function_tabs.addTab(self.download_tab, "下载")

        # 项目1: 项目门牌号筛选已删除；改为单一 Project 工作表精确筛选。
        # 数据源筛选改为 6 类流程类型（项目2）。
        self.source_box = QGroupBox()
        source_layout = QGridLayout(self.source_box)
        source_layout.setHorizontalSpacing(8)
        source_layout.setColumnStretch(1, 1)
        source_layout.setColumnStretch(3, 1)
        # 项目2: 数据源 → 6 类 DISPLAY_FLOW_TYPES。映射 record["display_type"]。
        from lark_pro.schema import (
            DISPLAY_FLOW_TYPES as _LP_DISPLAY_FLOW_TYPES,
            DEFAULT_FLOW_TYPE_FILTER as _LP_DEFAULT_FLOW_TYPE_FILTER,
            DEFAULT_STATUS_FILTER as _LP_DEFAULT_STATUS_FILTER,
        )
        self.cmb_source_filter = CheckableComboBox("筛选流程类型 (映射流程类型列)")
        for ft in _LP_DISPLAY_FLOW_TYPES:
            self.cmb_source_filter.add_check_item(
                ft, ft, ft in _LP_DEFAULT_FLOW_TYPE_FILTER
            )
        self.cmb_status_filter = CheckableComboBox("筛选流程状态")
        for status in list(LARK_STATUSES) + ["Ramp"]:
            self.cmb_status_filter.add_check_item(
                status, status, status in _LP_DEFAULT_STATUS_FILTER
            )
        # 数据源筛选改为“确认筛选”按钮触发：勾选数据源/状态时只暂存改动，
        # 显示“有待确认改动”提示，点击按钮才真正应用，避免每勾选一行就重新筛选。
        from lark_pro.views import CONFIRM_FILTER_BTN_STYLE, CONFIRM_FILTER_BTN_LABEL
        self.btn_apply_source_filter = QPushButton(CONFIRM_FILTER_BTN_LABEL)
        self.btn_apply_source_filter.setStyleSheet(CONFIRM_FILTER_BTN_STYLE)
        self.btn_apply_source_filter.setToolTip("勾选/取消勾选数据源后点击此按钮才会应用筛选")
        self.lbl_source_filter_pending = QLabel("")
        self.lbl_source_filter_pending.setStyleSheet("color:#d93025;font-weight:bold;")
        source_layout.addWidget(QLabel("数据源 (流程类型)"), 0, 0)
        source_layout.addWidget(self.cmb_source_filter, 0, 1)
        source_layout.addWidget(QLabel("流程状态"), 0, 2)
        source_layout.addWidget(self.cmb_status_filter, 0, 3)
        source_layout.addWidget(self.btn_apply_source_filter, 0, 4)
        source_layout.addWidget(self.lbl_source_filter_pending, 1, 0, 1, 5)
        self.filter_tab_layout.addWidget(QLabel("数据源筛选栏"))
        self.filter_tab_layout.addWidget(self.source_box)

        # 项目1: 项目筛选 — 单一 ProjectFilterWidget，下拉选项=Project 表 ID+Name。
        if USE_NEW_GRID:
            try:
                from lark_pro.views.project_filter import ProjectFilterWidget
                self._v2_project_filter = ProjectFilterWidget(self)
                self._v2_project_filter.setMinimumHeight(300)
                self._v2_project_filter.filterChanged.connect(self._v2_apply_filters)
                self.filter_tab_layout.addWidget(QLabel("项目筛选"))
                self.filter_tab_layout.addWidget(self._v2_project_filter, 1)
            except Exception as e:
                print(f"ProjectFilterWidget init warning: {e}")

        self.filter_tab_layout.addStretch()

        # 项目3: 旧组合条件检索栏（ComboConditionRow + combo_box）已删除。
        # combo_tab 现在只承载 v2 ComboFilterPanel。filter_fields 保留供兼容代码读取。
        self.filter_fields = {
            "display_type": "A 类型",
            "process_id": "B 编号/支付时间",
            "status_text": "C 类型/状态",
            "name": "D 项目/费用名称",
            "has_attachment": "E 是否有附件",
            "link": "F 链接",
            "attachment_count_text": "G 附件数量",
            "reason": "H 支付原因",
            "detail": "I 支付明细",
            "cost_code": "K 动态成本Cost Code",
            "payer": "L 付款单位",
            "payee": "M 收款单位",
            "amount": "N 金额",
            "door_numbers": "Q/R 门牌号",
        }
        if USE_NEW_GRID:
            try:
                from lark_pro.views.combo_filter import ComboFilterPanel
                from lark_pro.views.grid_columns import COLUMNS as _V2_COLUMNS
                field_items = [(c.key, c.label) for c in _V2_COLUMNS]
                self._v2_combo_panel = ComboFilterPanel(
                    field_items, date_field_key="request_no", parent=self,
                )
                self._v2_combo_panel.filterChanged.connect(self._v2_apply_filters)
                self.combo_tab_layout.addWidget(QLabel("组合筛选"))
                self.combo_tab_layout.addWidget(self._v2_combo_panel, 1)
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"ComboFilterPanel init failed: {e}")
                self._v2_combo_panel = None
        self.combo_tab_layout.addStretch()

        data_widget = QWidget()
        data_layout = QVBoxLayout(data_widget)
        data_layout.setContentsMargins(0, 0, 0, 0)
        toolbar = QHBoxLayout()
        self.btn_columns = QPushButton("数据列显示/隐藏")
        self.btn_group_cost = QPushButton("按成本代码归类展示")
        self.btn_export_excel = QPushButton("导出 Excel")
        self.btn_export_csv = QPushButton("导出 CSV")
        self.btn_find = QPushButton("Ctrl+F 检索")
        self.btn_detach_table = QPushButton("单独窗口查看")
        self.btn_auto_row_height = QPushButton("自动调整行高")
        self.btn_reset_row_height = QPushButton("返回默认行高")
        self.lbl_summary = QLabel("数据总行数：0 | 收款人：0 | 总金额：0")
        self.lbl_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setStyleSheet(
            "font-size: 14px; font-weight: bold; color: #174ea6; "
            "background: #eef3fb; border: 1px solid #c9d6ea; border-radius: 8px; padding: 7px;"
        )
        toolbar.addWidget(self.btn_columns)
        toolbar.addWidget(self.btn_group_cost)
        toolbar.addWidget(self.btn_export_excel)
        toolbar.addWidget(self.btn_export_csv)
        toolbar.addWidget(self.btn_find)
        if not USE_NEW_GRID:
            toolbar.addWidget(self.btn_detach_table)
        toolbar.addWidget(self.btn_auto_row_height)
        toolbar.addWidget(self.btn_reset_row_height)
        # Phase 9.1 — when the v2 grid is active, TopToolbar already provides
        # 列显示/隐藏 + 导出 + 按成本代码分组 (科目视角). Hide the duplicates
        # here so the user sees one canonical button per action.
        if USE_NEW_GRID:
            self.btn_columns.setVisible(False)
            self.btn_group_cost.setVisible(False)
            self.btn_export_excel.setVisible(False)
            self.btn_export_csv.setVisible(False)
        self.lbl_table_hint = QLabel("提示：双击链接列打开链接；点击表头可选择排序/筛选，右键表格可单个下载或翻译。")
        self.lbl_table_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_table_hint.setStyleSheet("color: #d93025; font-weight: bold;")
        toolbar.addWidget(self.lbl_table_hint)
        toolbar.addStretch()
        data_layout.addLayout(toolbar)
        if USE_NEW_GRID:
            self.lbl_summary.setVisible(False)
        else:
            data_layout.addWidget(self.lbl_summary)

        # Phase 9.2 — 科目释义与预算 toolbar (warm beige to set it apart from
        # the freeze-column row below). Lives directly above the v2 grid.
        if USE_NEW_GRID:
            scope_bar_widget = QFrame(self)
            scope_bar_widget.setObjectName("scope_bar")
            scope_bar_widget.setStyleSheet(
                "#scope_bar { background:#F4ECE0; border:1px solid #D7C1A0; border-radius:6px; }"
                "#scope_bar QPushButton { color:#7C5E2C; background:#FBF6EE; border:1px solid #E0CDA9; "
                "padding:2px 10px; border-radius:3px; }"
                "#scope_bar QPushButton:hover { background:#F2E7CC; }"
                "#scope_bar QLabel { color:#7C5E2C; font-weight:bold; }"
            )
            scope_layout = QHBoxLayout(scope_bar_widget)
            scope_layout.setContentsMargins(8, 4, 8, 4)
            scope_layout.setSpacing(6)
            scope_layout.addWidget(QLabel("科目释义与预算："))
            for label, action_id in (
                ("科目释义 Excel",  "scope.explanation"),
                ("AL Homes Budget", "scope.budget_alhomes"),
                ("Alera Home Budget", "scope.budget_alera"),
                # 项目筛选改造：Project 工作表不再参与筛选勾稽，仅作为
                # 参考资料供用户随时点击查看（位于 Lark&Ramp.xlsm 内）。
                ("Project 工作表", "scope.project"),
                ("线上动态成本",     "scope.dynamic_cost"),
            ):
                btn = QPushButton(label)
                btn.clicked.connect(
                    lambda _checked=False, aid=action_id: self._scope_bar_action(aid)
                )
                if action_id == "scope.explanation":
                    btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                    btn.customContextMenuRequested.connect(
                        lambda pos, b=btn: self._show_scope_file_menu(b, pos)
                    )
                scope_layout.addWidget(btn)
            try:
                from lark_pro.services.embed_browser import ONLINE_LINKS
                online_items = list(ONLINE_LINKS.items())
            except Exception:
                online_items = []
            for action_id, (label, _url) in online_items:
                if action_id.startswith("scope."):
                    continue
                btn = QPushButton(label)
                btn.clicked.connect(
                    lambda _checked=False, aid=action_id: self._scope_bar_action(aid)
                )
                scope_layout.addWidget(btn)
            scope_layout.addStretch()
            data_layout.addWidget(scope_bar_widget)

        # Batch B1 + Fix 2: freeze-column controls. View toggle / undo / redo
        # / columns dialog now live on TopToolbar, so this bar is dedicated
        # to grid-display actions.
        if USE_NEW_GRID:
            grid_bar = QHBoxLayout()
            grid_bar.setSpacing(8)
            grid_bar.addWidget(QLabel("冻结列："))
            self._v2_freeze_btn = QPushButton("冻结到当前列")
            self._v2_freeze_btn.setToolTip("把表格当前选中列以左的所有列固定在左侧不随横向滚动")
            self._v2_freeze_btn.clicked.connect(self._v2_freeze_at_current)
            self._v2_unfreeze_btn = QPushButton("取消冻结")
            self._v2_unfreeze_btn.clicked.connect(self._v2_unfreeze)
            self._v2_freeze_status = QLabel("当前未冻结")
            self._v2_freeze_status.setStyleSheet("color: #5f6368;")
            grid_bar.addWidget(self._v2_freeze_btn)
            grid_bar.addWidget(self._v2_unfreeze_btn)
            grid_bar.addWidget(self._v2_freeze_status)
            grid_bar.addSpacing(16)
            self._v2_flow_group_cost_btn = QPushButton("按成本科目展示")
            self._v2_flow_group_cost_btn.setCheckable(True)
            self._v2_flow_group_cost_btn.setToolTip("流程视角专属：按动态成本 Cost Code 归类并按 Cost Code 顺序展示")
            self._v2_flow_group_cost_btn.toggled.connect(self._v2_on_flow_group_cost_toggled)
            self._v2_flow_group_cost_btn.setVisible(False)
            grid_bar.addWidget(self._v2_flow_group_cost_btn)
            self._v2_metric_mode_btn = QPushButton("指标：单价")
            self._v2_metric_mode_btn.setCheckable(True)
            self._v2_metric_mode_btn.setToolTip("指标分析专属：切换单价指标 / 单方指标")
            self._v2_metric_mode_btn.toggled.connect(self._v2_on_metric_mode_toggled)
            self._v2_metric_mode_btn.setVisible(False)
            grid_bar.addWidget(self._v2_metric_mode_btn)
            self._v2_summary_filter_btn = self._v2_create_summary_filter_button(self)
            self._v2_summary_filter_btn.setVisible(False)
            grid_bar.addWidget(self._v2_summary_filter_btn)
            self._v2_summary_project_btn = QToolButton(self)
            self._v2_summary_project_btn.setText("成本汇总项目 ▾")
            self._v2_summary_project_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            self._v2_summary_project_btn.setVisible(False)
            self._v2_rebuild_summary_project_menu()
            grid_bar.addWidget(self._v2_summary_project_btn)

            # 多级排序状态：显示当前活跃的排序链，便于用户查看 / 清空。
            self._v2_sort_status = QLabel("排序：无")
            self._v2_sort_status.setStyleSheet("color:#5f6368;")
            self._v2_sort_status.setToolTip("多级排序：优先级 1=最早设置；点击右侧『清空排序』按钮清除全部排序。")
            grid_bar.addWidget(self._v2_sort_status)
            self._v2_clear_sorts_btn = QPushButton("清空排序")
            self._v2_clear_sorts_btn.setToolTip("清除当前视角的所有多级排序条件")
            self._v2_clear_sorts_btn.clicked.connect(self._v2_clear_all_header_sorts)
            grid_bar.addWidget(self._v2_clear_sorts_btn)
            grid_bar.addSpacing(8)

            # 多项目矩阵状态徽章：三态指示 + 矩阵专属操作菜单。
            self._v2_matrix_status = QLabel("矩阵：未启用")
            self._v2_matrix_status.setStyleSheet("color:#5f6368;")
            self._v2_matrix_status.setToolTip(
                "多项目矩阵视角:在 ProjectFilter 选中 >=2 个 canonical 项目并切换到"
                "供应商/指标/合约/科目视角时,自动按项目并列展示。"
            )
            grid_bar.addWidget(self._v2_matrix_status)
            self._v2_matrix_btn = QToolButton(self)
            self._v2_matrix_btn.setText("矩阵 ▾")
            self._v2_matrix_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            matrix_menu = QMenu(self._v2_matrix_btn)
            self._v2_matrix_toggle_action = matrix_menu.addAction(
                "退出横向矩阵模式", self._v2_toggle_matrix_disabled,
            )
            self._v2_matrix_toggle_action.setCheckable(True)
            matrix_menu.addSeparator()
            matrix_menu.addAction("全部项目展开明细", self._v2_matrix_expand_all)
            matrix_menu.addAction("全部项目折叠明细", self._v2_matrix_collapse_all)
            matrix_menu.addSeparator()
            matrix_menu.addAction("自定义展开明细列…", self._v2_open_matrix_detail_dialog)
            self._v2_matrix_btn.setMenu(matrix_menu)
            grid_bar.addWidget(self._v2_matrix_btn)
            grid_bar.addSpacing(8)

            # 缓存与冲突管理：刷新前生成快照，用户可随时查看/导出/查看保护单元格。
            self._v2_cache_btn = QToolButton(self)
            self._v2_cache_btn.setText("缓存管理 ▾")
            self._v2_cache_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            cache_menu = QMenu(self._v2_cache_btn)
            cache_menu.addAction("查看缓存目录", self._v2_open_cache_folder)
            cache_menu.addAction("立即生成快照", self._v2_snapshot_now)
            cache_menu.addAction("导出最近的快照…", self._v2_export_latest_snapshot)
            cache_menu.addSeparator()
            cache_menu.addAction("查看被保护/冲突单元格…", self._v2_show_protected_cells_dialog)
            self._v2_cache_btn.setMenu(cache_menu)
            grid_bar.addWidget(self._v2_cache_btn)

            grid_bar.addStretch()
            data_layout.addLayout(grid_bar)
            # Compat shims so existing code that references the old radio /
            # button attributes keeps working. The TopToolbar drives the
            # actual UI; these objects just track / mirror state.
            self._v2_rb_contract = None
            self._v2_rb_cost_code = None
            self._v2_view_group = None
            self._v2_undo_btn = None
            self._v2_redo_btn = None

        self.table_model = RecordTableModel(self)
        self.table = QTableView()
        self.table.setModel(self.table_model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSortingEnabled(False)
        self.table.setAlternatingRowColors(True)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().sectionClicked.connect(self.show_header_menu)
        self.table.doubleClicked.connect(self.handle_table_double_click)
        self.table.customContextMenuRequested.connect(self.show_table_context_menu)
        self.table.selectionModel().selectionChanged.connect(self.update_selection_stats)
        if USE_NEW_GRID:
            # When the new grid is active, hide the legacy QTableView entirely.
            # Keeping the instance alive preserves all the legacy code paths
            # (selection_stats, copy_selection, downloads, etc.) that still
            # wire into self.table, but the user only sees the new Grid.
            self.table.setVisible(False)
            data_layout.addWidget(self.table)
        else:
            data_layout.addWidget(self.table, 1)

        # Batch A2: the new lark_pro Grid widget.
        if USE_NEW_GRID:
            try:
                from lark_pro.views.grid import Grid
                from lark_pro.views.grid_columns import ViewMode
                self._v2_view_mode = ViewMode.FLOW
                self._v2_dyn_grid = Grid(dropdown_provider=self._dropdown_options, parent=self)
                self._v2_dyn_grid.cellEdited.connect(self._v2_on_cell_edited)
                self._v2_dyn_grid.rowClicked.connect(self._v2_on_row_clicked)
                self._v2_dyn_grid.rowDoubleClicked.connect(self._v2_on_row_double_clicked)
                self._v2_dyn_grid.contextRequest.connect(self._v2_grid_context_stub)
                # Phase 8.2 — Excel-like header menu on section click.
                self._v2_dyn_grid.headerMenuRequested.connect(self._v2_show_grid_header_menu)
                # Excel-like 列组 +/- 折叠/展开
                self._v2_dyn_grid.groupToggleRequested.connect(self._v2_on_group_toggle)
                # Phase 8.5 — live selection statistics on the bottom-right
                # label. selectionChanged fires every time the user changes
                # selection (drag, click, Shift+click, Ctrl+arrow, etc.).
                try:
                    sm = self._v2_dyn_grid.selectionModel()
                    if sm is not None:
                        sm.selectionChanged.connect(
                            lambda *_: self._v2_update_selection_stats()
                        )
                except Exception as e:
                    print(f"v2 selection signal wire warning: {e}")
                data_layout.addWidget(self._v2_dyn_grid, 1)
                if self._v2_top_toolbar is not None:
                    self._v2_top_toolbar.set_view_mode(ViewMode.FLOW.value)
                self._v2_set_home_view_mode(ViewMode.FLOW.value)
                self._v2_update_subject_group_buttons()
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"v2 Grid init failed, falling back to legacy table: {e}")
                self._v2_dyn_grid = None
                # Fall back to the legacy table since the new grid did not
                # appear: restore stretch and make it visible again.
                self.table.setMaximumHeight(16777215)
                self.table.setVisible(True)

        if USE_NEW_GRID:
            self._v2_grid_summary_bar = QLabel("当前展示：流程 0 | Lark 0 / Ramp 0 | 流程金额 0.00 | 拆分金额 0.00")
            self._v2_grid_summary_bar.setObjectName("v2_grid_summary_bar")
            self._v2_grid_summary_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self._v2_grid_summary_bar.setStyleSheet(
                "font-size: 13px; font-weight: 600; color: #0f5132; "
                "background: #e9f5ee; border: 1px solid #b7dfc4; "
                "border-radius: 4px; padding: 6px 10px;"
            )
            data_layout.addWidget(self._v2_grid_summary_bar)

        # Batch A5: undo/redo stack for cell edits. The TopToolbar buttons
        # are toggled via the canUndoChanged / canRedoChanged signals.
        if USE_NEW_GRID:
            self._v2_undo_stack = QUndoStack(self)
            if self._v2_top_toolbar is not None:
                self._v2_undo_stack.canUndoChanged.connect(self._v2_top_toolbar.btn_undo.setEnabled)
                self._v2_undo_stack.canRedoChanged.connect(self._v2_top_toolbar.btn_redo.setEnabled)
                self._v2_top_toolbar.btn_undo.setEnabled(False)
                self._v2_top_toolbar.btn_redo.setEnabled(False)
            QShortcut(QKeySequence("Ctrl+Z"), self, activated=self._v2_undo_stack.undo)
            QShortcut(QKeySequence("Ctrl+Y"), self, activated=self._v2_undo_stack.redo)
            QShortcut(QKeySequence("Ctrl+Shift+Z"), self, activated=self._v2_undo_stack.redo)

        self.lbl_selection_stats = QLabel("选区：金额数量0 合计0.00 平均0.00")
        self.lbl_selection_stats.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.lbl_selection_stats.setStyleSheet("font-size: 13px; font-weight: bold; color: #188038; padding: 4px;")
        data_layout.addWidget(self.lbl_selection_stats)
        self.lbl_feature_hint = QLabel("高级功能：右键翻译/单行下载 | 视角切换（科目/合约） | 冻结到当前列 | Ctrl+Z/Y 撤销重做 | 列显示隐藏 | 项目 / 组合检索 / 流程状态筛选")
        self.lbl_feature_hint.setWordWrap(True)
        self.lbl_feature_hint.setStyleSheet("color: #5f6368; background: #ffffff; border: 1px solid #e8edf5; border-radius: 6px; padding: 5px;")
        data_layout.addWidget(self.lbl_feature_hint)
        self.budget_box = QGroupBox()
        budget_layout = QHBoxLayout(self.budget_box)
        budget_layout.setContentsMargins(8, 8, 8, 8)
        self.btn_scope_excel = QPushButton("打开科目释义 Excel")
        self.btn_al_budget = QPushButton("AL Homes Budget")
        self.btn_alera_budget = QPushButton("Alera Home Budget")
        self.btn_dynamic_cost = QPushButton("线上动态成本")
        budget_layout.addWidget(QLabel("科目释义与预算栏"))
        budget_layout.addWidget(self.btn_scope_excel)
        budget_layout.addWidget(self.btn_al_budget)
        budget_layout.addWidget(self.btn_alera_budget)
        budget_layout.addWidget(self.btn_dynamic_cost)
        budget_layout.addStretch()
        self.budget_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if USE_NEW_GRID:
            self.data_panel = data_widget
            root.addWidget(data_widget, 1)
        else:
            self.data_panel = CollapsiblePanel("数据展示栏", data_widget)
            root.addWidget(self.data_panel, 1)

        self.download_box = QGroupBox()
        download_layout = QGridLayout(self.download_box)
        self.btn_select_dir = QPushButton("选择保存地址")
        self.lbl_dir_status = QLabel("尚未选择保存路径")
        self.lbl_dir_status.setStyleSheet("color: #d93025; font-weight: bold;")
        self.cmb_save_mode = QComboBox()
        self.cmb_save_mode.addItem("按Lark流程归类保存", SAVE_MODE_DIRECT)
        self.cmb_save_mode.addItem("按成本代码归类后再按Lark流程归类保存", SAVE_MODE_COST_CODE)
        self.cmb_save_mode.addItem("直接保存到所选地址", SAVE_MODE_FLAT)
        self.chk_show_browser = QCheckBox("显示下载浏览器窗口")
        self.btn_start = QPushButton("开始下载筛选出的附件")
        self.btn_pause = QPushButton("暂停下载")
        self.btn_resume = QPushButton("继续下载")
        self.btn_cancel = QPushButton("取消下载")
        self.btn_retry_failed = QPushButton("手动重试失败任务")
        self.lbl_download_hint = QLabel("批量下载：选择保存地址和保存方式后点击开始。单个下载：在数据展示栏某一行右键选择下载。翻译：右键单元格选择翻译，需联网。")
        self.lbl_download_hint.setWordWrap(True)
        self.lbl_task_stats = QLabel("数量：总0 已下载0 剩余0 成功0 失败0")
        self.lbl_file_stats = QLabel("文件：成功0")
        self.lbl_time_stats = QLabel("时间：预测总时间00:00:00 已用00:00:00 剩余00:00:00")
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(False)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.btn_retry_failed.setEnabled(False)
        download_layout.addWidget(self.btn_select_dir, 0, 0)
        download_layout.addWidget(self.lbl_dir_status, 0, 1, 1, 2)
        download_layout.addWidget(QLabel("保存方式"), 0, 3)
        download_layout.addWidget(self.cmb_save_mode, 0, 4)
        download_layout.addWidget(self.chk_show_browser, 0, 5)
        download_layout.addWidget(self.btn_start, 1, 0)
        download_layout.addWidget(self.btn_pause, 1, 1)
        download_layout.addWidget(self.btn_resume, 1, 2)
        download_layout.addWidget(self.btn_cancel, 1, 3)
        download_layout.addWidget(self.btn_retry_failed, 1, 4)
        download_layout.addWidget(self.lbl_download_hint, 2, 0, 1, 6)
        download_layout.addWidget(self.lbl_task_stats, 3, 0, 1, 2)
        download_layout.addWidget(self.lbl_file_stats, 3, 2)
        download_layout.addWidget(self.lbl_time_stats, 3, 3, 1, 3)
        self.download_tab_layout.addWidget(QLabel("下载功能栏"))
        self.download_tab_layout.addWidget(self.download_box)
        # Phase 7.3 — budget_box is moved out of this tab when the v2 grid is
        # enabled; the new scope toolbar above the grid covers that surface.
        if not USE_NEW_GRID:
            self.download_tab_layout.addWidget(self.budget_box)
        else:
            self.budget_box.setVisible(False)
        self.download_tab_layout.addStretch()
        if USE_NEW_GRID and self._v2_ribbon is not None:
            if self._v2_top_toolbar is not None:
                self._v2_ribbon.add_page("开始", self._v2_top_toolbar)
            self._v2_ribbon.add_page("数据源", self.filter_tab)
            self._v2_ribbon.add_page("组合筛选", self.combo_tab)
            self._v2_ribbon.add_page("下载", self.download_tab)
            self.controls_layout.addWidget(self._v2_ribbon)
        QTimer.singleShot(0, self.adjust_controls_splitter_height)

        self.filter_timer = QTimer(self)
        self.filter_timer.setSingleShot(True)
        self.filter_timer.setInterval(250)
        self.filter_timer.timeout.connect(self.apply_filters)
        # 项目1: 不再连接 cmb_door_filter 的信号（控件已删除）。
        # 数据源/状态筛选改为只标记“待确认”，不自动重新筛选；
        # 真正应用由 btn_apply_source_filter 触发。
        self.cmb_source_filter.checkedChanged.connect(self._on_source_filter_pending)
        self.cmb_status_filter.checkedChanged.connect(self._on_source_filter_pending)
        self.btn_apply_source_filter.clicked.connect(self._on_source_filter_confirmed)
        # 项目3: 旧组合筛选按钮已删除，不再连接。
        self.btn_columns.clicked.connect(self.show_column_menu)
        self.btn_group_cost.clicked.connect(self.toggle_cost_grouping)
        self.btn_export_excel.clicked.connect(lambda: self.export_data("excel"))
        self.btn_export_csv.clicked.connect(lambda: self.export_data("csv"))
        self.btn_find.clicked.connect(self.show_search_dialog)
        self.btn_detach_table.clicked.connect(self.show_detached_table)
        self.btn_auto_row_height.clicked.connect(self.apply_auto_row_height)
        self.btn_reset_row_height.clicked.connect(self.reset_row_height)
        self.btn_select_dir.clicked.connect(self.select_directory)
        self.btn_start.clicked.connect(self.start_download_initial)
        self.btn_pause.clicked.connect(self.pause_download)
        self.btn_resume.clicked.connect(self.resume_download)
        self.btn_cancel.clicked.connect(self.cancel_download)
        self.btn_retry_failed.clicked.connect(self.retry_failed_tasks)
        self.btn_scope_excel.clicked.connect(self.open_scope_excel)
        self.btn_al_budget.clicked.connect(lambda: webbrowser.open("https://z1wxnr4c1l.sg.larksuite.com/sheets/Qm6qsfHvbhUhR6tpHN8uBtlfsjf?sheet=xmx1Vp"))
        self.btn_alera_budget.clicked.connect(lambda: webbrowser.open("https://z1wxnr4c1l.sg.larksuite.com/sheets/DwCjscL0ZhSqkBtnCbflN0VMg0c?sheet=0MzXBe"))
        self.btn_dynamic_cost.clicked.connect(lambda: webbrowser.open("https://z1wxnr4c1l.sg.larksuite.com/wiki/QYb2wbE04igkHhkplqrlpkp0gqg?table=tblgPRgxFv8UiQQe&view=vew3ukw5NP"))

        QShortcut(QKeySequence.StandardKey.Copy, self.table, self.copy_selection)
        QShortcut(QKeySequence("Ctrl+F"), self, self.show_search_dialog)

    def apply_branding(self):
        icon_path = os.path.join(self.script_dir(), "logo.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

    def excel_requirements_text(self):
        return (
            "请选择 Lark&Ramp 动态数据 Excel 文件，程序按固定格式识别：\n\n"
            "1. 工作表名称必须是：Lark&Ramp_total。\n"
            "2. 程序按固定物理列读取，Q/R 的 D门牌号、FG门牌号可以隐藏但不能删除。\n"
            "3. 必需列：A 流程类型、B Request No.、C Status、D 流程描述PROJECT、E 是否有附件、F URL、"
            "G 附件数量、H Reason for payment、I Details、J 流程描述COST CODE、K 软件分析COST CODE、"
            "L 付款人、M 收款人、N Amount、O 流程拆分Amount、P 软件拆分Amount、Q D门牌号、R FG门牌号、"
            "S 流程描述项目地址、T 软件分析项目地址、U 流程拆分行、V 拆分金额依据、W 备注。\n"
            "4. A 列类型支持 Speed Request1/2/3、Payment - Entity Expense、Payment - Project Expense、"
            "Payment - Project Expense (Hard Cost)、Payment - Project Expense (Soft Cost)、Ramp。\n"
            "5. C 列必须是 Ramp，或 Lark 流程状态：Approved、Recalled、Rejected、Under Review。\n"
            "6. 前端可编辑列只写回软件分析COST CODE、软件分析项目地址、软件拆分Amount和备注；"
            "流程描述、付款信息、状态编号和隐藏缓存列保持只读。"
        )

    def show_excel_requirements(self):
        QMessageBox.information(self, "Excel 文件格式说明", self.excel_requirements_text())

    # 项目3: 旧组合筛选 ComboConditionRow 已删除；保留以下方法的空实现，
    # 供仍调用它们的兼容代码使用（v2 ComboFilterPanel 已接管真实筛选逻辑）。
    def add_combo_condition_row(self):
        return None

    def remove_combo_condition_row(self, row):
        return None

    def combo_conditions(self):
        return []

    def adjust_controls_splitter_height(self):
        if not hasattr(self, "controls_container"):
            return
        max_controls_height = max(360, int(max(self.height(), 620) * 0.45))
        if getattr(self, "_v2_ribbon", None) is not None:
            self.controls_container.setMaximumHeight(max_controls_height)
            self.controls_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            return
        controls_height = min(self.controls_layout.sizeHint().height() + 8, max_controls_height)
        self.controls_container.setMaximumHeight(controls_height)
        self.controls_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def show_detached_table(self):
        # Phase 12 — prefer the v2 grid clone when the new UI is enabled so
        # the detached window reflects the same column groupings, hidden
        # columns, freeze settings, and split-row colors as the main grid.
        if USE_NEW_GRID and self._v2_dyn_grid is not None:
            dlg = V2GridDetachedDialog(self)
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
            # Keep a reference so the GC doesn't kill the window.
            if not hasattr(self, "_v2_detached_dialogs"):
                self._v2_detached_dialogs = []
            self._v2_detached_dialogs.append(dlg)
            dlg.finished.connect(
                lambda _=None, d=dlg: self._v2_detached_dialogs.remove(d)
                if d in self._v2_detached_dialogs else None
            )
            return
        if self.detached_table_window is None:
            self.detached_table_window = TableViewerDialog(self)
            self.detached_table_window.finished.connect(lambda _=None: setattr(self, "detached_table_window", None))
        self.detached_table_window.show()
        self.detached_table_window.raise_()
        self.detached_table_window.activateWindow()
        self.detached_table_window.refresh_row_height()

    def apply_auto_row_height(self):
        self.auto_row_height_enabled = True
        if USE_NEW_GRID and self._v2_dyn_grid is not None:
            self._v2_dyn_grid.setWordWrap(True)
            self._v2_dyn_grid.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            self._v2_dyn_grid.resizeRowsToContents()
            return
        self.table.setWordWrap(True)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.resizeRowsToContents()
        if self.detached_table_window:
            self.detached_table_window.apply_auto_row_height()

    def reset_row_height(self):
        self.auto_row_height_enabled = False
        if USE_NEW_GRID and self._v2_dyn_grid is not None:
            self._v2_dyn_grid.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            self._v2_dyn_grid.verticalHeader().setDefaultSectionSize(22)
            for row in range(self._v2_dyn_grid.model().rowCount()):
                self._v2_dyn_grid.setRowHeight(row, 22)
            return
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.verticalHeader().setDefaultSectionSize(28)
        for row in range(self.table_model.rowCount()):
            self.table.setRowHeight(row, 28)
        if self.detached_table_window:
            self.detached_table_window.reset_row_height()

    def set_table_sorting_enabled(self, enabled):
        self.table.horizontalHeader().setEnabled(enabled)
        if self.detached_table_window:
            self.detached_table_window.table.horizontalHeader().setEnabled(enabled)

    def refresh_table_row_heights(self):
        if self.auto_row_height_enabled:
            self.table.resizeRowsToContents()
        else:
            self.table.verticalHeader().setDefaultSectionSize(28)
        if self.detached_table_window:
            self.detached_table_window.refresh_row_height()

    def load_default_excel(self, startup=False, allow_during_refresh=False):
        default_path = os.path.join(self.script_dir(), "Lark&Ramp.xlsm")
        if not os.path.exists(default_path):
            if not startup:
                QMessageBox.warning(self, "未找到文件", f"脚本同目录下未找到：\n{default_path}\n\n请使用“选择 Excel 文件”手动导入。")
            return
        self.load_excel(default_path, silent=startup, allow_during_refresh=allow_during_refresh)

    def select_excel_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 Lark&Ramp 动态数据 Excel", self.script_dir(), "Excel Files (*.xlsm *.xlsx)")
        if path:
            self.load_excel(path)

    def load_excel(self, path, silent=False, allow_during_refresh=False):
        if self.download_active and not self.confirm_cancel_for_refilter():
            return
        if self.refresh_active() and not allow_during_refresh:
            QMessageBox.information(self, "正在更新", "当前正在更新 Lark/Ramp 数据源，请等待完成后再导入 Excel。")
            return
        self.silent_excel_load = silent
        self.set_loading_state(True, f"正在后台导入：{os.path.basename(path)} ...")
        if self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible():
            self.update_lark_refresh_stage("正在展示数据", 96)
            self.update_ramp_refresh_stage("正在展示数据", 96)
        if USE_NEW_PIPELINE:
            self._v2_load_workbook(path)
        else:
            self.excel_worker = ExcelLoadWorker(path)
            self.excel_worker.loaded.connect(self.on_excel_loaded)
            self.excel_worker.failed.connect(self.on_excel_failed)
            self.excel_worker.finished.connect(lambda: self.set_loading_state(False))
            self.excel_worker.start()

    def set_loading_state(self, loading, text=None):
        busy = loading
        self.btn_auto_excel.setEnabled(not busy)
        self.btn_refresh_lark_data.setEnabled(not busy)
        self.btn_select_excel.setEnabled(not busy)
        self.btn_excel_help.setEnabled(not busy)
        if loading and (self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible()):
            text = "正在展示数据"
        if text:
            self.lbl_excel_status.setText(text)
            self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")

    def refresh_active(self):
        return bool(getattr(self, "refresh_pending", set())) or self.lark_refresh_active or self.ramp_refresh_active

    def start_lark_data_refresh(self, update_lark=True, update_ramp=True, sources=None):
        if self.download_active:
            QMessageBox.information(self, "正在下载", "当前已有下载任务运行，请完成或取消后再更新数据源。")
            return
        if self.excel_worker and self.excel_worker.isRunning():
            QMessageBox.information(self, "正在导入", "当前正在导入 Excel，请等待完成后再更新数据源。")
            return
        if self.refresh_active():
            return
        selected_sources = set(sources or [])
        if not selected_sources:
            if update_lark:
                selected_sources.update({SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK})
            if update_ramp:
                selected_sources.add(SOURCE_RAMP)
        if not selected_sources:
            self.load_default_excel(startup=True)
            return

        # 刷新前先生成一份完整快照，便于事后查看保护单元格/冲突或回滚。
        try:
            cache = getattr(self, "_lark_pro_cache", None)
            if cache is not None:
                cache.snapshot_async()
        except Exception as e:
            print(f"pre-refresh snapshot warning: {e}")

        self.refresh_failures = []
        self.refresh_successes = []
        self.refresh_pending = set(selected_sources)
        self.refresh_results = {}
        self.source_refresh_workers = {}
        self.defer_excel_calculation_for_batch = len(selected_sources) > 1
        self.pending_lark_sources = [
            key for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK)
            if key in selected_sources
        ]
        show_lark = bool(selected_sources & {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK})
        show_ramp = SOURCE_RAMP in selected_sources
        labels = "、".join(SOURCE_LABELS.get(s, s) for s in selected_sources)
        self.set_refresh_ui(True, f"后台更新中：{labels}", show_lark=show_lark, show_ramp=show_ramp)
        if show_lark:
            self.update_lark_refresh_stage("Speed/Payment 后台更新中", 0)
            self.set_source_refresh_progress(SOURCE_SPEED_LARK, "等待开始", 0, visible=SOURCE_SPEED_LARK in selected_sources)
            self.set_source_refresh_progress(SOURCE_PAYMENT_LARK, "等待开始", 0, visible=SOURCE_PAYMENT_LARK in selected_sources)
        else:
            self.lbl_lark_refresh_status.setText("Lark: 本次跳过")
            self.lbl_lark_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
            self.set_source_refresh_progress(SOURCE_SPEED_LARK, "本次跳过", 0, visible=False)
            self.set_source_refresh_progress(SOURCE_PAYMENT_LARK, "本次跳过", 0, visible=False)
        if show_ramp:
            self.update_ramp_refresh_stage("正在等待用户导出/链接", 0)
            if hasattr(self, "btn_ramp_manual_done"):
                self.btn_ramp_manual_done.setVisible(True)
                self.btn_ramp_manual_done.setEnabled(True)
        else:
            self.lbl_ramp_refresh_status.setText("Ramp: 本次跳过")
            self.lbl_ramp_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")

        for source_key in list(selected_sources):
            if source_key in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}:
                continue
            worker = self._create_source_refresh_worker(source_key)
            if worker is None:
                self.refresh_pending.discard(source_key)
                self.refresh_failures.append(f"{SOURCE_LABELS.get(source_key, source_key)}: 暂未接入自动更新")
                continue
            self.source_refresh_workers[source_key] = worker
            if source_key == SOURCE_RAMP:
                worker.defer_excel_calculation = self.defer_excel_calculation_for_batch
                worker.progress.connect(self.on_ramp_refresh_progress)
                worker.require_action_signal.connect(self.show_ramp_refresh_action_warning)
                worker.succeeded.connect(lambda target, artifact, sk=source_key: self.on_source_refresh_succeeded(sk, target, artifact))
                worker.failed.connect(lambda error, sk=source_key: self.on_source_refresh_failed(sk, error))
            else:
                worker.progress.connect(lambda text, sk=source_key: self.on_lark_source_refresh_progress(sk, text))
                worker.require_login_signal.connect(self.show_lark_refresh_login_warning)
                worker.succeeded.connect(self.on_source_refresh_succeeded)
                worker.failed.connect(self.on_source_refresh_failed)
            worker.start()

        self._start_next_lark_source_refresh()
        self.finish_combined_refresh_if_ready()

    def _start_next_lark_source_refresh(self):
        if not getattr(self, "pending_lark_sources", None):
            return
        if any(
            key in self.source_refresh_workers and self.source_refresh_workers[key].isRunning()
            for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK)
        ):
            return
        source_key = self.pending_lark_sources.pop(0)
        worker = self._create_source_refresh_worker(source_key)
        if worker is None:
            self.refresh_pending.discard(source_key)
            self.refresh_failures.append(f"{SOURCE_LABELS.get(source_key, source_key)}: 暂未接入自动更新")
            self._start_next_lark_source_refresh()
            return
        self.source_refresh_workers[source_key] = worker
        worker.defer_excel_calculation = self.defer_excel_calculation_for_batch
        worker.progress.connect(lambda text, sk=source_key: self.on_lark_source_refresh_progress(sk, text))
        worker.require_login_signal.connect(self.show_lark_refresh_login_warning)
        worker.succeeded.connect(self.on_source_refresh_succeeded)
        worker.failed.connect(self.on_source_refresh_failed)
        worker.start()

    def _create_source_refresh_worker(self, source_key):
        if source_key == SOURCE_SPEED_LARK:
            return SpeedLarkRefreshWorker(self.script_dir())
        if source_key == SOURCE_PAYMENT_LARK:
            return PaymentLarkRefreshWorker(self.script_dir())
        if source_key == SOURCE_RAMP:
            return RampDataRefreshWorker(self.script_dir())
        return None

    def set_refresh_ui(self, refreshing, text=None, show_lark=None, show_ramp=None):
        self.btn_auto_excel.setEnabled(not refreshing)
        self.btn_refresh_lark_data.setEnabled(not refreshing)
        self.btn_select_excel.setEnabled(not refreshing)
        self.btn_excel_help.setEnabled(not refreshing)
        self.btn_start.setEnabled(False if refreshing else self.btn_start.isEnabled())
        self.btn_retry_failed.setEnabled(False if refreshing else self.btn_retry_failed.isEnabled())
        self.lark_refresh_progress.setVisible(refreshing if show_lark is None else bool(show_lark))
        self.ramp_refresh_progress.setVisible(refreshing if show_ramp is None else bool(show_ramp))
        if not refreshing and hasattr(self, "btn_ramp_manual_done"):
            self.btn_ramp_manual_done.setVisible(False)
        if not refreshing:
            for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK):
                self.set_source_refresh_progress(key, "空闲", 0, visible=False)
        if text:
            self.lbl_excel_status.setText(text)
            self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")

    def restore_after_refresh(self):
        self.btn_auto_excel.setEnabled(True)
        self.btn_refresh_lark_data.setEnabled(True)
        self.btn_select_excel.setEnabled(True)
        self.btn_excel_help.setEnabled(True)
        self.check_ready()
        self.btn_retry_failed.setEnabled(len(self.failed_task_list) > 0)

    def on_lark_refresh_progress(self, text):
        if text.startswith("__STAGE__|"):
            parts = text.split("|", 2)
            if len(parts) == 3:
                try:
                    self.update_lark_refresh_stage(parts[1], int(parts[2]))
                except ValueError:
                    pass

    def update_lark_refresh_stage(self, stage, percent):
        percent = max(0, min(100, percent))
        self.lbl_lark_refresh_status.setText(f"Lark: {stage}")
        self.lbl_lark_refresh_status.setStyleSheet("color: #174ea6; font-weight: bold;")
        self.lark_refresh_progress.setVisible(True)
        self.lark_refresh_progress.setValue(percent)
        self.lark_refresh_progress.setFormat(f"{percent}%")

    def on_lark_source_refresh_progress(self, source_key, text):
        if text.startswith("__STAGE__|"):
            parts = text.split("|", 2)
            if len(parts) == 3:
                try:
                    label = SOURCE_LABELS.get(source_key, source_key)
                    self.update_lark_refresh_stage(f"{label}: {parts[1]}", int(parts[2]))
                    self.set_source_refresh_progress(source_key, parts[1], int(parts[2]), visible=True)
                except ValueError:
                    pass

    def set_source_refresh_progress(self, source_key, stage, percent, visible=True):
        if source_key == SOURCE_SPEED_LARK:
            label = getattr(self, "lbl_speed_refresh_status", None)
            bar = getattr(self, "speed_refresh_progress", None)
            prefix = "Speed"
        elif source_key == SOURCE_PAYMENT_LARK:
            label = getattr(self, "lbl_payment_refresh_status", None)
            bar = getattr(self, "payment_refresh_progress", None)
            prefix = "Payment"
        else:
            return
        if label is not None:
            label.setText(f"{prefix}: {stage}")
            label.setStyleSheet("color: #174ea6; font-weight: bold;" if visible else "color: #5f6368; font-weight: bold;")
        if bar is not None:
            bar.setVisible(bool(visible))
            bar.setValue(max(0, min(100, int(percent))))
            bar.setFormat(f"{max(0, min(100, int(percent)))}%")

    def on_ramp_refresh_progress(self, text):
        if text.startswith("__STAGE__|"):
            parts = text.split("|", 2)
            if len(parts) == 3:
                try:
                    self.update_ramp_refresh_stage(parts[1], int(parts[2]))
                except ValueError:
                    pass

    def update_ramp_refresh_stage(self, stage, percent):
        percent = max(0, min(100, percent))
        self.lbl_ramp_refresh_status.setText(f"Ramp: {stage}")
        self.lbl_ramp_refresh_status.setStyleSheet("color: #6f42c1; font-weight: bold;")
        self.ramp_refresh_progress.setVisible(True)
        self.ramp_refresh_progress.setValue(percent)
        self.ramp_refresh_progress.setFormat(f"{percent}%")

    def show_lark_refresh_login_warning(self):
        QMessageBox.information(
            self,
            "需要飞书登录",
            "系统检测到您尚未登录飞书。\n\n请在弹出的浏览器窗口中完成登录，程序会自动继续导出最新数据。"
        )

    def show_ramp_refresh_action_warning(self, message):
        self.lbl_ramp_refresh_status.setText(f"Ramp: {message}")
        self.lbl_ramp_refresh_status.setStyleSheet("color: #6f42c1; font-weight: bold;")
        if hasattr(self, "btn_ramp_manual_done") and SOURCE_RAMP in getattr(self, "refresh_pending", set()):
            self.btn_ramp_manual_done.setVisible(True)
            self.btn_ramp_manual_done.setEnabled(True)

    def confirm_ramp_manual_download_link(self):
        worker = getattr(self, "source_refresh_workers", {}).get(SOURCE_RAMP)
        if worker is not None and hasattr(worker, "confirm_manual_download_link_sent"):
            worker.confirm_manual_download_link_sent()
            self.lbl_ramp_refresh_status.setText("Ramp: 已确认，后台等待飞书链接表")
            self.lbl_ramp_refresh_status.setStyleSheet("color: #6f42c1; font-weight: bold;")
            self.btn_ramp_manual_done.setEnabled(False)
            self.btn_ramp_manual_done.setVisible(False)

    def on_source_refresh_succeeded(self, source_key, target_path, artifact_path):
        label = SOURCE_LABELS.get(source_key, source_key)
        self.refresh_pending.discard(source_key)
        self.refresh_successes.append(label)
        self.refresh_results[source_key] = ("success", target_path, artifact_path)
        self._set_source_meta(
            source_key,
            status="success",
            detail=os.path.basename(artifact_path or target_path or ""),
            excel_path=target_path or "",
        )
        if source_key == SOURCE_RAMP:
            self.update_ramp_refresh_stage("Ramp 数据已保存", 100)
            if hasattr(self, "btn_ramp_manual_done"):
                self.btn_ramp_manual_done.setVisible(False)
        else:
            self.update_lark_refresh_stage(f"{label} 数据已保存", 100)
            self.set_source_refresh_progress(source_key, "数据已保存", 100, visible=True)
            self._start_next_lark_source_refresh()
        if not getattr(self, "defer_excel_calculation_for_batch", False):
            self.schedule_refresh_reload()
        self.finish_combined_refresh_if_ready()

    def on_source_refresh_failed(self, source_key, error):
        label = SOURCE_LABELS.get(source_key, source_key)
        self.refresh_pending.discard(source_key)
        self.refresh_failures.append(f"{label}: {error}")
        self.refresh_results[source_key] = ("failed", error)
        self._set_source_meta(source_key, status="failed", detail=str(error), excel_path="")
        if source_key == SOURCE_RAMP:
            self.lbl_ramp_refresh_status.setText("Ramp: 更新失败")
            self.lbl_ramp_refresh_status.setStyleSheet("color: #d93025; font-weight: bold;")
            if hasattr(self, "btn_ramp_manual_done"):
                self.btn_ramp_manual_done.setVisible(False)
        else:
            self.lbl_lark_refresh_status.setText(f"{label}: 更新失败")
            self.lbl_lark_refresh_status.setStyleSheet("color: #d93025; font-weight: bold;")
            self.set_source_refresh_progress(source_key, "更新失败", 100, visible=True)
            self._start_next_lark_source_refresh()
        self.finish_combined_refresh_if_ready()

    def schedule_refresh_reload(self):
        if self.refresh_reload_timer is None:
            self.refresh_reload_timer = QTimer(self)
            self.refresh_reload_timer.setSingleShot(True)
            self.refresh_reload_timer.timeout.connect(self._run_scheduled_refresh_reload)
        self.refresh_reload_timer.start(900)

    def _run_scheduled_refresh_reload(self):
        if self.excel_worker and self.excel_worker.isRunning():
            self.schedule_refresh_reload()
            return
        worker = getattr(self, "_lark_pro_load_worker", None)
        if worker is not None and worker.isRunning():
            self.schedule_refresh_reload()
            return
        default_path = os.path.join(self.script_dir(), "Lark&Ramp.xlsm")
        if not os.path.exists(default_path):
            self.lbl_excel_status.setText("数据源已更新，但未找到 Lark&Ramp.xlsm")
            self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
            return
        self.lbl_excel_status.setText("数据源已更新，正在自动刷新当前展示")
        self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")
        self.load_default_excel(startup=True, allow_during_refresh=True)

    def finish_combined_refresh_if_ready(self):
        if self.refresh_active():
            return
        self.restore_after_refresh()
        if self.refresh_successes and getattr(self, "defer_excel_calculation_for_batch", False):
            self.start_deferred_workbook_recalculate()
            return
        if self.refresh_failures:
            if self.refresh_successes:
                self.lbl_excel_status.setText("部分数据源更新失败；成功项已写入并将自动刷新")
                self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
                self.lbl_excel_status.setToolTip("\n\n".join(self.refresh_failures))
            else:
                self.lbl_excel_status.setText("数据源更新失败")
                self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
                self.lbl_excel_status.setToolTip("\n\n".join(self.refresh_failures))
        else:
            updated = " 和 ".join(self.refresh_successes) if self.refresh_successes else "所选"
            self.lbl_excel_status.setText(f"{updated} 数据源已更新，正在自动刷新")
            self.lbl_excel_status.setStyleSheet("color: #188038; font-weight: bold;")
            self.lbl_excel_status.setToolTip("")

    def start_deferred_workbook_recalculate(self):
        target_path = os.path.join(self.script_dir(), LARK_TARGET_WORKBOOK_NAME)
        if self.recalculate_worker is not None and self.recalculate_worker.isRunning():
            return
        self.lbl_excel_status.setText("所有成功数据源已写入，正在统一计算并保存 XLSM")
        self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")
        self.recalculate_worker = WorkbookRecalculateWorker(target_path)
        self.recalculate_worker.succeeded.connect(self.on_deferred_recalculate_succeeded)
        self.recalculate_worker.failed.connect(self.on_deferred_recalculate_failed)
        self.recalculate_worker.start()

    def on_deferred_recalculate_succeeded(self, path):
        self.lbl_excel_status.setText("XLSM 已统一计算完成，正在自动刷新当前展示")
        self.lbl_excel_status.setStyleSheet("color: #188038; font-weight: bold;")
        self.defer_excel_calculation_for_batch = False
        self.schedule_refresh_reload()

    def on_deferred_recalculate_failed(self, error):
        self.lbl_excel_status.setText("XLSM 统一计算失败，已保留写入结果")
        self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
        self.lbl_excel_status.setToolTip(str(error))
        self.defer_excel_calculation_for_batch = False

    def on_excel_loaded(self, path, records):
        if self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible():
            if self.lark_refresh_progress.isVisible():
                self.update_lark_refresh_stage("正在展示数据", 98)
            if self.ramp_refresh_progress.isVisible():
                self.update_ramp_refresh_stage("正在展示数据", 98)
        self.excel_path = path
        self.all_records = records
        self.failed_task_list = []
        self.column_filters = {}
        self.refresh_header_filter_styles()
        self.refresh_door_filter_options()
        self.apply_filters()
        self.lbl_excel_status.setText(f"已分析 {len(records)} 条数据")
        self.lbl_excel_status.setStyleSheet("color: #188038; font-weight: bold;")
        if self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible():
            self.lark_refresh_progress.setValue(100)
            self.lark_refresh_progress.setFormat("100%")
            self.ramp_refresh_progress.setValue(100)
            self.ramp_refresh_progress.setFormat("100%")
            QTimer.singleShot(1200, lambda: self.lark_refresh_progress.setVisible(False))
            QTimer.singleShot(1200, lambda: self.ramp_refresh_progress.setVisible(False))
            QTimer.singleShot(1200, lambda: self.speed_refresh_progress.setVisible(False))
            QTimer.singleShot(1200, lambda: self.payment_refresh_progress.setVisible(False))
        if not self.silent_excel_load:
            QMessageBox.information(self, "导入完成", f"已导入 {len(records)} 行 Lark/Ramp 数据。")
        self.silent_excel_load = False

    def on_excel_failed(self, error):
        self.lbl_excel_status.setText("导入失败")
        self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
        if not self.silent_excel_load:
            QMessageBox.warning(self, "Excel 导入失败", f"无法识别所选 Excel。\n\n{self.excel_requirements_text()}\n\n错误详情：{error}")
        self.silent_excel_load = False

    # ------------------------------------------------------------------
    # Batch A — v2 data pipeline + grid integration
    # ------------------------------------------------------------------

    def _v2_load_workbook(self, path):
        """Kick off the new lark_pro pipeline on a QThread (Batch A1)."""
        self.ensure_lark_pro()
        if self._lark_pro_load_worker is not None and self._lark_pro_load_worker.isRunning():
            self._lark_pro_load_worker.wait(200)
        worker = LarkProLoadWorker(path, self.script_dir(), self._lark_pro_db)
        worker.loaded.connect(self._on_v2_loaded)
        worker.failed.connect(self._on_v2_load_failed)
        worker.finished.connect(lambda: self.set_loading_state(False))
        self._lark_pro_load_worker = worker
        worker.start()

    def _on_v2_loaded(self, path, records, cost_codes, projects, vendors, warnings):
        """Receiver for ``LarkProLoadWorker.loaded``.

        Re-populates both the legacy ``self.all_records`` dict list and the
        new ``self._lark_pro_records`` Record list, then refreshes both
        widgets.
        """
        try:
            self._lark_pro_records = list(records)
            self._v2_cost_summary_cache = None
            self._lark_pro_cost_codes = cost_codes
            self._lark_pro_projects = projects
            self._lark_pro_vendors = vendors
            self._v2_summary_project_filter = None
            self._v2_rebuild_summary_project_menu()
            # Build split engine for the new grid (single source of truth for
            # split rows; Batch C will deepen this).
            try:
                from lark_pro.split_engine import SplitEngine
                self._lark_pro_split_engine = SplitEngine(projects, cost_codes)
            except Exception as e:
                print(f"split engine init warning: {e}")
                self._lark_pro_split_engine = None
            # 项目筛选改造：不再与 Project 工作表做勾稽关系，
            # 候选项目名称完全来自 sw_project_addr 列实际单元格内容。
            # Project 工作表改由 scope_bar 的「Project 工作表」按钮直接打开。
            self._refresh_project_filter_candidates()
            # 首次加载后按用户命名空间还原项目/组合/数据源/表头筛选，避免每次启动都要重选。
            if not getattr(self, "_v2_active_filters_restored", False):
                try:
                    self._v2_restore_active_filters()
                except Exception as e:
                    print(f"restore active filters warning: {e}")
                try:
                    self._v2_restore_matrix_expanded()
                except Exception as e:
                    print(f"restore matrix expanded warning: {e}")
                self._v2_active_filters_restored = True
            # 组合筛选栏不再预填数据源默认值；数据源筛选仅由「数据源筛选栏」负责。
            # Build legacy dict list from Record objects so downloads, the
            # legacy QTableView, door filter, etc. keep working.
            legacy_records = [self._record_to_legacy_dict(rec) for rec in records]
            self.excel_path = path
            # Mirror to a v2-namespaced attr so Phase 14.1 save-back can find
            # the source workbook without depending on legacy state.
            self._lark_pro_excel_path = path
            self.all_records = legacy_records
            self.failed_task_list = []
            self.column_filters = {}
            self.refresh_header_filter_styles()
            self.refresh_door_filter_options()
            # Populate primary filter state before split precompute decides
            # whether the first v2 refresh should be deferred.
            self._v2_in_apply = True
            try:
                self.apply_filters()
            finally:
                self._v2_in_apply = False

            # Phase 1.5 — try the persistent split cache before falling back
            # to a full background precompute. Returns True if a worker was
            # spawned (caller defers grid refresh until it finishes).
            if not self._maybe_start_split_precompute(path):
                # Either the cache hydrated synchronously, or the engine
                # is unavailable — either way we can refresh the grid now.
                self._v2_apply_filters()

            self.lbl_excel_status.setText(f"已分析 {len(records)} 条数据 (v2)")
            self.lbl_excel_status.setStyleSheet("color: #188038; font-weight: bold;")
            if warnings:
                preview = "\n".join(warnings[:5])
                more = f"\n…另有 {len(warnings)-5} 条警告" if len(warnings) > 5 else ""
                self.lbl_excel_status.setToolTip(f"表头警告：\n{preview}{more}")
            if self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible():
                self.lark_refresh_progress.setValue(100)
                self.lark_refresh_progress.setFormat("100%")
                self.ramp_refresh_progress.setValue(100)
                self.ramp_refresh_progress.setFormat("100%")
                QTimer.singleShot(1200, lambda: self.lark_refresh_progress.setVisible(False))
                QTimer.singleShot(1200, lambda: self.ramp_refresh_progress.setVisible(False))
                QTimer.singleShot(1200, lambda: self.speed_refresh_progress.setVisible(False))
                QTimer.singleShot(1200, lambda: self.payment_refresh_progress.setVisible(False))
            if not self.silent_excel_load:
                QMessageBox.information(self, "导入完成", f"已导入 {len(records)} 行 Lark/Ramp 数据 (v2 管线)。")
            self.silent_excel_load = False
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._on_v2_load_failed(str(e))

    # ------------------------------------------------------------------
    # Phase 1.5 — split-row precompute + persistent cache
    # ------------------------------------------------------------------

    def _maybe_start_split_precompute(self, excel_path: str) -> bool:
        """Hydrate fresh split cache or rebuild stale cache in the background."""
        cache = self._lark_pro_split_cache
        engine = self._lark_pro_split_engine
        records = self._lark_pro_records
        if cache is None or engine is None or not records or not excel_path:
            return False

        try:
            status = cache.status(excel_path)
            self._lark_pro_split_fingerprint = status.fingerprint
        except Exception as e:
            print(f"SplitCacheService.status error: {e}")
            return False

        if status.fresh and status.row_count > 0:
            # Fast path — hydrate the engine and skip the precompute thread.
            try:
                db_rows = cache.load_all()
                engine.hydrate_from_db_rows(db_rows)
                print(
                    f"split cache: hydrated {len(db_rows):,} rows for "
                    f"{status.record_count:,} records (fresh)"
                )
                return False
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"hydrate failed, falling back to full precompute: {e}")

        missing = [r for r in records if r.record_id not in engine.rows_by_record]
        if not missing:
            return False
        print(f"split cache: stale/missing; precomputing {len(missing):,} records in background")
        worker = SplitPrecomputeWorker(missing, engine, cache, excel_path, status.fingerprint, parent=self)
        worker.progress.connect(self._on_split_precompute_progress)
        worker.finished_ok.connect(self._on_split_precompute_finished)
        worker.failed.connect(self._on_split_precompute_failed)
        worker.finished.connect(lambda: setattr(self, "_split_precompute_worker", None))
        self._split_precompute_worker = worker
        if len(missing) >= 1000:
            dlg = QProgressDialog("正在后台准备拆分缓存...", "取消", 0, len(missing), self)
            dlg.setWindowTitle("正在准备数据展示栏")
            dlg.setWindowModality(Qt.WindowModality.WindowModal)
            dlg.setMinimumDuration(500)
            dlg.canceled.connect(worker.request_abort)
            self._split_progress_dialog = dlg
            dlg.show()
        worker.start()
        return True

    def _on_split_precompute_progress(self, done: int, total: int, message: str):
        dlg = self._split_progress_dialog
        if dlg is None:
            return
        try:
            dlg.setMaximum(max(1, total))
            dlg.setValue(done)
            dlg.setLabelText(message)
        except Exception:
            pass

    def _on_split_precompute_finished(self, record_count: int, row_count: int):
        dlg = self._split_progress_dialog
        if dlg is not None:
            try:
                dlg.close()
            except Exception:
                pass
            self._split_progress_dialog = None
        self._split_precompute_worker = None
        self._v2_contracts_by_row_cache = None
        cache = getattr(self, "_lark_pro_cache", None)
        if cache is not None and hasattr(cache, "mark_dirty"):
            cache.mark_dirty()
        try:
            self._v2_apply_filters()
        except Exception as e:
            print(f"refresh after precompute warning: {e}")
        # Update status label so the user sees the cache landed.
        try:
            self.lbl_excel_status.setText(
                f"已分析 {record_count:,} 条数据 (v2，拆分行 {row_count:,})"
            )
            self.lbl_excel_status.setStyleSheet("color: #188038; font-weight: bold;")
        except Exception:
            pass

    def _on_split_precompute_failed(self, error: str):
        dlg = self._split_progress_dialog
        if dlg is not None:
            try:
                dlg.close()
            except Exception:
                pass
            self._split_progress_dialog = None
        self._split_precompute_worker = None
        print(f"SplitPrecomputeWorker failed: {error}")
        # Fall back to legacy on-demand split path (auto_split runs in presenter).
        try:
            self._v2_apply_filters()
        except Exception:
            pass

    def _on_v2_load_failed(self, error):
        # If the new pipeline fails for any reason and we have a legacy
        # ExcelLoadWorker available, fall back to it so the user still sees
        # something rather than a blank app.
        print(f"v2 pipeline failed: {error}")
        if USE_NEW_PIPELINE:
            # Try the legacy path as a safety net.
            try:
                self.excel_worker = ExcelLoadWorker(self.excel_path or os.path.join(self.script_dir(), "Lark&Ramp.xlsm"))
                self.excel_worker.loaded.connect(self.on_excel_loaded)
                self.excel_worker.failed.connect(self.on_excel_failed)
                self.excel_worker.finished.connect(lambda: self.set_loading_state(False))
                self.excel_worker.start()
                self.lbl_excel_status.setText("v2 加载失败，正在尝试旧管线…")
                self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
                return
            except Exception:
                pass
        self.on_excel_failed(error)

    def _refresh_project_filter_candidates(self) -> None:
        """收集所有 record 的 ``sw_project_addr``（按 ``|`` 拆分后去重）作为
        ProjectFilterWidget 候选项。

        本方法**不**走 ProjectIndex 也**不**改写 record 字段；候选完全来自
        用户的项目名称列实际单元格内容。
        """
        if self._v2_project_filter is None:
            return
        names = set()
        for rec in self._lark_pro_records or []:
            try:
                addr = rec.get("sw_project_addr") or rec.get("desc_project_addr")
            except Exception:
                addr = ""
            if not addr:
                continue
            for tok in str(addr).split("|"):
                tok = tok.strip()
                if tok:
                    names.add(tok)
        try:
            self._v2_project_filter.set_project_names(sorted(names, key=str.casefold))
        except Exception as e:
            print(f"_refresh_project_filter_candidates warning: {e}")

    def _auto_resolve_project_addresses(self) -> None:
        """项目 1.3 — 把每条 record 的 sw_project_addr 通过 ProjectIndex 解析。

        - 唯一匹配（含 S0069-NN → S0069-00 母项目折叠）→ 改写 sw_project_addr
          为 ``" | ".join(parent.name)``，这样筛选与显示都用规范化项目名。
        - 多义匹配（如 ``1158`` 同时对应多个母项目）→ 不改写，记入
          ``self._lark_pro_ambiguous_addrs`` 并在加载完成后弹一次提示。
        - 完全未匹配 → 记入 ``self._lark_pro_unmatched_addrs``，推送给
          ProjectFilterWidget 显示在下拉下方。
        """
        self._lark_pro_unmatched_addrs = []
        self._lark_pro_ambiguous_addrs = []
        index = self._lark_pro_projects
        if index is None or not getattr(index, "all", []):
            return
        try:
            from lark_pro.project_map import resolve_record_addresses
        except Exception as e:
            print(f"_auto_resolve_project_addresses import warning: {e}")
            return
        unmatched_set = set()
        for rec in self._lark_pro_records:
            addr = rec.get("sw_project_addr") or rec.get("desc_project_addr")
            if not addr:
                continue
            matches, unmatched = resolve_record_addresses(addr, index)
            if not matches:
                continue
            normalized_parts = []
            ambiguous_in_row = []
            for m in matches:
                if m.is_matched and m.matched is not None:
                    normalized_parts.append(m.matched.name)
                elif m.ambiguous:
                    # 保留原 token 以便用户人工区分。
                    normalized_parts.append(m.token)
                    ambiguous_in_row.append((m.token, list(m.ambiguous)))
                else:
                    normalized_parts.append(m.token)
            if unmatched:
                unmatched_set.update(unmatched)
            if ambiguous_in_row:
                self._lark_pro_ambiguous_addrs.append(
                    (rec.record_id, addr, ambiguous_in_row)
                )
            new_value = " | ".join(p for p in normalized_parts if p)
            if new_value and new_value != addr:
                rec.effective["sw_project_addr"] = new_value
        self._lark_pro_unmatched_addrs = sorted(unmatched_set)
        # 把未匹配清单推到筛选栏下方。
        if self._v2_project_filter is not None:
            try:
                self._v2_project_filter.set_unmatched(self._lark_pro_unmatched_addrs)
            except Exception as e:
                print(f"set_unmatched warning: {e}")
        # 多义提示：启动后弹一次（只在有歧义时弹）。
        if self._lark_pro_ambiguous_addrs:
            try:
                preview_lines = []
                for rid, addr, ambs in self._lark_pro_ambiguous_addrs[:8]:
                    cand_text = "; ".join(
                        f"{tok} → " + " / ".join(p.display for p in projs[:3])
                        for tok, projs in ambs
                    )
                    preview_lines.append(f"  • record #{rid}  «{addr}»\n      {cand_text}")
                more = (
                    f"\n…另有 {len(self._lark_pro_ambiguous_addrs) - 8} 行未列出。"
                    if len(self._lark_pro_ambiguous_addrs) > 8 else ""
                )
                QMessageBox.information(
                    self,
                    "项目地址歧义提示",
                    "以下行的项目地址数字相同（无法自动唯一映射），\n"
                    "请人工在数据展示栏修改对应的项目名称单元格：\n\n"
                    + "\n".join(preview_lines)
                    + more,
                )
            except Exception as e:
                print(f"ambiguous prompt warning: {e}")

    def _record_to_legacy_dict(self, rec):
        """Map a lark_pro ``Record`` to the legacy dict shape expected by
        ``DownloadWorker`` / ``RecordTableModel`` / the legacy filters.
        """
        ft_group = rec.flow_type_group
        source_type = "Ramp" if ft_group == "Ramp" else "Lark"
        # Door numbers: prefer the dedicated D / FG cache columns, otherwise
        # fall back to extracting from sw_project_addr / desc_project_addr.
        door_text = rec.get("d_door_numbers") or rec.get("fg_door_numbers")
        if not door_text:
            door_text = rec.get("sw_project_addr") or rec.get("desc_project_addr")
        cost_code = rec.get("sw_cost_code") or rec.get("desc_cost_code")
        amount_text = rec.get("amount")
        record = {
            "record_id": rec.record_id,
            "record_key": getattr(rec, "record_key", ""),
            "excel_row": rec.excel_row,
            "source_type": source_type,
            "display_type": rec.display_flow_type,
            "lark_status": "" if source_type == "Ramp" else rec.get("status"),
            "status_text": rec.status_text,
            "process_id": rec.get("request_no"),
            "payment_date": rec.payment_date,
            "name": rec.get("desc_project"),
            "has_attachment": rec.get("has_attachment"),
            "link": rec.get("url"),
            "attachment_count": parse_int(rec.get("attachment_count")),
            "attachment_count_text": rec.get("attachment_count"),
            "reason": rec.get("desc_reason"),
            "detail": rec.get("desc_details"),
            "cost_code": cost_code,
            "payer": rec.get("payer"),
            "payee": rec.get("payee"),
            "amount": amount_text,
            "amount_value": parse_amount(amount_text),
            "door_numbers": door_text,
            "door_tokens": {tok.lower() for tok in tokenize_door_numbers(door_text)},
            "search_cache": "",
            "web_count_text": "等待扫描",
            "actual_count_text": "0",
            "validation_text": "等待校验",
            "progress_text": "0%",
            "task_status_text": "等待中",
        }
        searchable = [
            record["display_type"], record["source_type"], record["status_text"],
            record["process_id"], record["name"], record["door_numbers"],
            record["reason"], record["detail"], record["cost_code"],
            record["payer"], record["payee"], record["amount"], record["link"],
        ]
        record["search_cache"] = normalize_for_search(" ".join(searchable))
        return record

    def _dropdown_options(self, key, row):
        """Provider for Grid combo-box editors (Batch A2 + Phase 6.4)."""
        try:
            if key == "cost_codes":
                if self._lark_pro_cost_codes is not None:
                    return self._lark_pro_cost_codes.dropdown_options()
                return []
            if key == "projects":
                # 项目1.5: 把 ProjectIndex 项目（"Project ID  Name"）和用户自建项目
                # 合并展示。下拉里显示完整 display；用户输入纯 Project ID 通过
                # QCompleter 的 MatchContains 自动跳到对应行。
                base = []
                if self._lark_pro_projects is not None:
                    base = list(self._lark_pro_projects.dropdown_options())
                customs = self._load_custom_projects()
                if customs:
                    seen = set(base)
                    for name in customs:
                        if name and name not in seen:
                            base.append(name)
                            seen.add(name)
                return base
            if key == "contract_kind":
                return ["主合同", "变更合同"]
            if key == "yes_no":
                return ["是", "否"]
            if key == "area_types":
                try:
                    from lark_pro.cost_logic import AREA_TYPES
                    return list(AREA_TYPES)
                except Exception:
                    return []
            if key in {"units", "unit"}:
                # Phase 6.4 — cache the unit list on first request so we don't
                # re-read the Excel sheet on every dropdown open.
                if not hasattr(self, "_v2_units_cache") or not self._v2_units_cache:
                    try:
                        from lark_pro.unit_loader import load_units
                        self._v2_units_cache = load_units(self.script_dir())
                    except Exception as e:
                        print(f"unit_loader.load_units error: {e}")
                        self._v2_units_cache = []
                return list(self._v2_units_cache)
            return []
        except Exception as e:
            print(f"dropdown_options({key}) error: {e}")
            return []

    # 项目 1.5 — 自建项目持久化（settings.custom_projects = JSON list）。
    def _load_custom_projects(self):
        if hasattr(self, "_custom_projects_cache") and self._custom_projects_cache is not None:
            return list(self._custom_projects_cache)
        names = []
        try:
            from lark_pro.db import SettingsDAO
            if self._lark_pro_db is not None:
                raw = SettingsDAO(self._lark_pro_db).get("custom_projects")
                if raw:
                    import json as _json
                    try:
                        decoded = _json.loads(raw)
                        if isinstance(decoded, list):
                            names = [str(x) for x in decoded if x]
                    except Exception:
                        names = [s.strip() for s in raw.split("|") if s.strip()]
        except Exception as e:
            print(f"_load_custom_projects warning: {e}")
        self._custom_projects_cache = names
        return list(names)

    def _save_custom_projects(self, names):
        try:
            import json as _json
            from lark_pro.db import SettingsDAO
            if self._lark_pro_db is None:
                return
            SettingsDAO(self._lark_pro_db).set(
                "custom_projects", _json.dumps(list(names), ensure_ascii=False)
            )
            self._custom_projects_cache = list(names)
        except Exception as e:
            print(f"_save_custom_projects warning: {e}")

    def _register_custom_project_value(self, value):
        """Tease apart a sw_project_addr value (possibly "A | B | C") and add
        any token that doesn't appear in the Project sheet to the custom
        project list, so the next dropdown opens with the new option present.
        """
        if not value:
            return
        try:
            tokens = [t.strip() for t in str(value).split("|") if t.strip()]
            if not tokens:
                return
            existing_names = set()
            existing_ids = set()
            if self._lark_pro_projects is not None:
                for p in self._lark_pro_projects.all:
                    existing_names.add(p.name.casefold())
                    existing_names.add(p.display.casefold())
                    if p.project_id:
                        existing_ids.add(p.project_id.casefold())
            customs = list(self._load_custom_projects())
            existing_customs = {c.casefold() for c in customs}
            changed = False
            for tok in tokens:
                tok_cf = tok.casefold()
                if tok_cf in existing_names or tok_cf in existing_ids:
                    continue
                if tok_cf in existing_customs:
                    continue
                customs.append(tok)
                existing_customs.add(tok_cf)
                changed = True
            if changed:
                self._save_custom_projects(customs)
        except Exception as e:
            print(f"_register_custom_project_value warning: {e}")

    def _v2_project_aliases(self) -> dict:
        if self._lark_pro_db is None:
            return {}
        try:
            import json as _json
            from lark_pro.db import SettingsDAO
            raw = SettingsDAO(self._lark_pro_db).get("project_aliases")
            data = _json.loads(raw) if raw else {}
            return data if isinstance(data, dict) else {}
        except Exception as e:
            print(f"_v2_project_aliases warning: {e}")
            return {}

    def _v2_project_alias_ignores(self) -> list:
        if self._lark_pro_db is None:
            return []
        try:
            import json as _json
            from lark_pro.db import SettingsDAO
            raw = SettingsDAO(self._lark_pro_db).get("project_alias_ignores")
            data = _json.loads(raw) if raw else []
            return data if isinstance(data, list) else []
        except Exception as e:
            print(f"_v2_project_alias_ignores warning: {e}")
            return []

    def _v2_vendor_aliases(self) -> dict:
        if self._lark_pro_db is None:
            return {}
        try:
            import json as _json
            from lark_pro.db import SettingsDAO
            raw = SettingsDAO(self._lark_pro_db).get("vendor_aliases")
            data = _json.loads(raw) if raw else {}
            return data if isinstance(data, dict) else {}
        except Exception as e:
            print(f"_v2_vendor_aliases warning: {e}")
            return {}

    def _v2_save_project_alias(self, raw_token: str, project_id: str) -> None:
        if self._lark_pro_db is None:
            return
        try:
            import json as _json
            from lark_pro.db import SettingsDAO
            dao = SettingsDAO(self._lark_pro_db)
            data = self._v2_project_aliases()
            data[str(raw_token or "").strip()] = str(project_id or "").strip()
            dao.set("project_aliases", _json.dumps(data, ensure_ascii=False))
            self._v2_project_alias_version += 1
            self._v2_cost_summary_cache = None
        except Exception as e:
            print(f"_v2_save_project_alias warning: {e}")

    def _v2_project_resolver(self):
        try:
            from lark_pro.project_map import ProjectResolver
            return ProjectResolver(
                self._lark_pro_projects,
                aliases=self._v2_project_aliases(),
                ignores=self._v2_project_alias_ignores(),
            )
        except Exception as e:
            print(f"_v2_project_resolver warning: {e}")
            return None

    def _v2_vendor_resolver(self):
        try:
            from lark_pro.project_map import VendorResolver
            return VendorResolver(
                self._lark_pro_vendors,
                aliases=self._v2_vendor_aliases(),
            )
        except Exception as e:
            print(f"_v2_vendor_resolver warning: {e}")
            return None

    def _v2_apply_filters(self):
        """Apply v2 filter chain on top of the legacy ``filtered_records``
        and rebuild the grid (Batch A4 + B3).

        Composition (all AND-ed):
            * Legacy filter set (data source / status only)
            * ProjectFilterWidget — required before any grid data is shown
            * ComboFilterPanel — user-defined secondary conditions (optional)

        Performance: address resolution runs only when the user has selected
        projects in the ProjectFilterWidget.
        """
        start = time.perf_counter()
        # 每次筛选发生变化时按用户命名空间持久化，重新打开软件即可恢复。
        self._v2_persist_active_filters()
        if not self._lark_pro_records:
            self._v2_refresh_grid([])
            return
        try:
            from lark_pro.views.grid_columns import ViewMode as _GridViewMode
            is_cost_summary = self._v2_view_mode == _GridViewMode.COST_SUMMARY
        except Exception:
            is_cost_summary = False
        proj_state = self._v2_project_filter.state() if self._v2_project_filter else None
        self._v2_handle_project_filter_change(proj_state)
        if proj_state is None or proj_state.is_empty():
            if is_cost_summary:
                self._v2_filtered_ids = None
                self._v2_show_project_select_hint(False)
                self._v2_refresh_grid([r for r in self._lark_pro_records if self._v2_summary_record_allowed(r)])
                self.update_data_stats()
                return
            if getattr(self, "_v2_project_drilldown_key", ""):
                proj_state = None
            else:
                self._v2_filtered_ids = set()
                self._v2_refresh_grid([])
                self._v2_show_project_select_hint(True)
                self.update_data_stats()
                return
        self._v2_show_project_select_hint(False)
        legacy_ids = {r.get("record_id") for r in self.filtered_records} if self.filtered_records else None
        need_project_filter = bool(getattr(proj_state, "selected_names", None))
        combo_conditions = []
        combo_logic = "all"
        if self._v2_combo_panel is not None:
            try:
                combo_conditions = self._v2_combo_panel.conditions()
                if hasattr(self._v2_combo_panel, "logic"):
                    combo_logic = self._v2_combo_panel.logic()
            except Exception as e:
                print(f"ComboFilterPanel.conditions error: {e}")
                combo_conditions = []
        drilldown_key = str(getattr(self, "_v2_project_drilldown_key", "") or "")
        resolver = self._v2_project_resolver() if drilldown_key else None
        # 成本汇总钻取 → 严格按双击行的 record_ids 集合限定;
        # 这是用户最新要求("跳转就意味着软件根据映射项目在数据源完成一次自动筛选")。
        summary_record_ids = (
            set(getattr(self, "_v2_summary_drilldown_record_ids", set()) or set())
            if getattr(self, "_v2_summary_drilldown_active", False)
            else None
        )
        survivors = []
        for rec in self._lark_pro_records:
            if legacy_ids is not None and rec.record_id not in legacy_ids:
                continue
            if summary_record_ids is not None and rec.record_id not in summary_record_ids:
                continue
            if getattr(self, "_v2_summary_drilldown_active", False) and not self._v2_summary_record_allowed(rec):
                continue
            if drilldown_key:
                addr = rec.get("sw_project_addr") or rec.get("desc_project_addr")
                resolutions = resolver.resolve_text(addr) if resolver is not None else []
                keys = {getattr(r, "project_id", "") or getattr(r, "key", "") for r in resolutions}
                if drilldown_key not in keys:
                    continue
            if need_project_filter:
                addr = rec.get("sw_project_addr") or rec.get("desc_project_addr")
                if not self._v2_project_filter_match(proj_state, addr_text=addr):
                    continue
            if combo_conditions and not self._v2_record_matches_combo(rec, combo_conditions, combo_logic):
                continue
            survivors.append(rec)
        self._v2_filtered_ids = {rec.record_id for rec in survivors}
        self._v2_perf(
            "v2_apply_filters.scan",
            start,
            records=len(self._lark_pro_records),
            survivors=len(survivors),
            combo=len(combo_conditions),
        )
        self._v2_refresh_grid(survivors)
        self.update_data_stats()

    def _v2_project_filter_signature(self, state):
        if state is None or state.is_empty():
            return None
        return (
            tuple(sorted(getattr(state, "selected_names", set()) or set())),
            getattr(state, "mode", ""),
            getattr(state, "match_mode", ""),
        )

    def _v2_handle_project_filter_change(self, state) -> None:
        sig = self._v2_project_filter_signature(state)
        if sig is None or sig == self._v2_last_project_filter_signature:
            return
        self._v2_last_project_filter_signature = sig
        if getattr(self, "_v2_suppress_project_default_view", False):
            return
        self._v2_clear_project_scoped_state()
        try:
            from lark_pro.views.grid_columns import ViewMode
            self._v2_remember_hidden_keys_for_mode()
            self._v2_remember_header_state_for_mode()
            self._v2_remember_frozen_count_for_mode()
            self._v2_view_mode = ViewMode.FLOW
            self._v2_hidden_keys = self._v2_hidden_keys_for_mode(ViewMode.FLOW)
            self._v2_load_header_state_for_mode(ViewMode.FLOW)
            self._v2_flow_group_by_cost_code = True
            self._v2_update_flow_group_cost_button()
            self._v2_update_subject_group_buttons()
            if self._v2_top_toolbar is not None:
                self._v2_top_toolbar.set_view_mode(ViewMode.FLOW.value)
            self._v2_set_home_view_mode(ViewMode.FLOW.value)
        except Exception as e:
            print(f"project default view warning: {e}")

    def _v2_clear_project_scoped_state(self) -> None:
        self._v2_project_drilldown_key = ""
        # 退出成本汇总钻取状态，否则后续的项目筛选会被 _v2_summary_record_allowed
        # 限制在汇总视角允许的小集合内，造成“项目筛选失效、数据为空”。
        self._v2_summary_drilldown_active = False
        self._v2_summary_drilldown_record_ids = set()
        self._v2_summary_drilldown_label = ""
        self.save_dir = ""
        if hasattr(self, "lbl_dir_status"):
            self.lbl_dir_status.setText("尚未选择保存路径")
            self.lbl_dir_status.setStyleSheet("color: #d93025; font-weight: bold;")
        if self._v2_combo_panel is not None:
            try:
                self._v2_combo_panel.blockSignals(True)
                self._v2_combo_panel.clear()
            finally:
                self._v2_combo_panel.blockSignals(False)
        self._v2_grid_header_filters = {}
        self._v2_grid_header_sorts = {}
        self._v2_header_filters_by_mode = {}
        self._v2_header_sorts_by_mode = {}
        self.column_filters = {}
        self._v2_update_header_markers()
        self.check_ready()

    def _v2_show_project_select_hint(self, show: bool) -> None:
        if not hasattr(self, "lbl_table_hint"):
            return
        if show:
            self.lbl_table_hint.setText(
                "请先在「项目 + 数据源」页勾选至少一个项目，数据展示栏才会加载数据。"
            )
            self.lbl_table_hint.setStyleSheet("color: #d93025; font-weight: bold;")
        elif not self.lbl_table_hint.text().startswith("当前显示"):
            self.lbl_table_hint.setText("")
            self.lbl_table_hint.setStyleSheet("")

    def _v2_combo_field_values(self, rec, key: str):
        """Map grid column keys to values matching what the v2 grid displays."""
        if key == "flow_type":
            return [rec.display_flow_type]
        if key == "flow_status":
            return [rec.status_text]
        if key == "flow_detail":
            try:
                from lark_pro.views.presenter import _compose_detail
                return [_compose_detail(rec)]
            except Exception:
                return [
                    "\n".join(
                        p for p in (
                            f"【原因】{rec.get('desc_reason')}" if rec.get("desc_reason") else "",
                            f"【明细】{rec.get('desc_details')}" if rec.get("desc_details") else "",
                            f"【归属】{rec.get('desc_project')}" if rec.get("desc_project") else "",
                        )
                        if p
                    )
                ]
        if key == "project_name":
            values = [rec.get("sw_project_addr"), rec.get("desc_project_addr")]
            eng = getattr(self, "_lark_pro_split_engine", None)
            if eng is not None:
                values.extend(
                    sr.project_name for sr in eng.rows_by_record.get(rec.record_id, [])
                    if getattr(sr, "project_name", "")
                )
            return [str(v) for v in values if v]
        if key in {"sw_cost_code", "split_amount", "split_basis", "split_row_type"}:
            values = []
            eng = getattr(self, "_lark_pro_split_engine", None)
            if eng is not None:
                for sr in eng.rows_by_record.get(rec.record_id, []):
                    if key == "sw_cost_code":
                        values.append(sr.cost_code)
                    elif key == "split_amount":
                        values.append(str(sr.split_amount or ""))
                    elif key == "split_basis":
                        values.append(sr.split_basis)
                    elif key == "split_row_type":
                        values.append(sr.level_label)
            return [str(v) for v in values if v]
        return [str(rec.get(key) or "")]

    def _v2_record_matches_combo(self, rec, conditions, logic="all"):
        """Apply all ComboFilterPanel conditions to a Record. All conditions
        must pass (AND). Each condition itself is keyword / column / mode."""
        if logic == "any":
            return any(self._v2_record_matches_combo_condition(rec, cond) for cond in conditions)
        for cond in conditions:
            if not self._v2_record_matches_combo_condition(rec, cond):
                return False
        return True

    def _v2_record_matches_combo_condition(self, rec, cond):
        try:
            if cond.is_empty():
                return True
            # Resolve cell texts for the selected columns.
            values = []
            for key in cond.keys:
                values.extend(self._v2_combo_field_values(rec, key))
            if not values:
                # No column chosen -> treat as searching the whole record.
                values = [str(v or "") for v in rec.effective.values()]
            # Keyword matching.
            if cond.terms:
                if cond.all_fields:
                    ok = all(
                        any(term.lower() in val.lower() for val in values)
                        for term in cond.terms
                    )
                else:
                    ok = any(
                        term.lower() in val.lower()
                        for term in cond.terms
                        for val in values
                    )
                if cond.exclude:
                    ok = not ok
                if not ok:
                    return False
            # Date range matching (against rec.payment_date if available).
            if cond.date_from or cond.date_to:
                pd_date = rec.payment_date
                if pd_date is None:
                    return False
                if cond.date_from and pd_date < cond.date_from:
                    return False
                if cond.date_to and pd_date > cond.date_to:
                    return False
        except Exception as e:
            print(f"_v2_record_matches_combo cond error: {e}")
            return True
        return True

    @staticmethod
    def _v2_project_filter_match(state, *, addr_text: str = ""):
        """Match project filter terms against each ``|``-separated token."""
        from lark_pro.views.project_filter import MODE_EXCLUDE
        from lark_pro.views.project_filter import MATCH_EXACT, project_name_matches
        selected = getattr(state, "selected_names", set()) or set()
        if not selected:
            return True
        match_mode = getattr(state, "match_mode", MATCH_EXACT) or MATCH_EXACT
        tokens = [t.strip() for t in (addr_text or "").split("|") if t.strip()]
        if match_mode == MATCH_EXACT:
            selected_cf = {str(term).casefold() for term in selected}
            hit = any(token.casefold() in selected_cf for token in tokens)
        else:
            hit = any(
                project_name_matches(token, term, match_mode)
                for token in tokens
                for term in selected
            )
        if state.mode == MODE_EXCLUDE:
            return not hit
        return hit  # MODE_INCLUDE 默认

    def _v2_compute_project_hide_ids(self, records):
        """Return the set of SplitRow.row_id values that should be hidden from
        the grid because they don't match the current project filter.

        The visible record set has already passed the record-level project
        filter in ``_v2_apply_filters``; this helper trims the per-record
        sub-rows so the 项目名称 column only shows the matched projects.

        新筛选语义：直接对 ``SplitRow.project_name`` 做字符串比对（与
        ``_v2_project_filter_match`` 保持一致），不再走 ProjectIndex。
        """
        try:
            if not USE_NEW_GRID or self._v2_project_filter is None:
                return set()
            state = self._v2_project_filter.state()
            if not state or not getattr(state, "selected_names", None):
                return set()
            split_engine = self._lark_pro_split_engine
            if split_engine is None:
                return set()
            hide: set = set()
            for rec in records:
                rows = split_engine.rows_by_record.get(rec.record_id) or []
                l2_rows = [r for r in rows if r.level == 2]
                l1_row = next((r for r in rows if r.level == 1), None)
                if not l2_rows:
                    continue
                children_by_parent = {}
                for r in rows:
                    if r.level == 3 and r.parent_row_id:
                        children_by_parent.setdefault(r.parent_row_id, []).append(r)
                kept_l2 = []
                for sr in l2_rows:
                    pname = sr.project_name or ""
                    if self._v2_project_filter_match(state, addr_text=pname):
                        kept_l2.append(sr)
                    else:
                        hide.add(sr.row_id)
                        # Also hide L3 grandchildren of an excluded L2.
                        for r in children_by_parent.get(sr.row_id, []):
                            hide.add(r.row_id)
                # If only a single L2 survives, collapse: hide L1 too so the
                # grid shows the single matched row only.
                if l1_row is not None and len(kept_l2) <= 1:
                    hide.add(l1_row.row_id)
            return hide
        except Exception as e:
            print(f"_v2_compute_project_hide_ids error: {e}")
            return set()

    # Phase 1.5 — the persistent split cache makes the previous 2,000-record
    # truncation unnecessary; QTableView is fully virtualised by Qt. We keep a
    # soft warning threshold so the user notices when filters are too wide.
    V2_GRID_WARN_RECORD_COUNT = 10000

    def _v2_refresh_grid(self, records=None):
        """Rebuild GridRow payloads via presenter and push to the new Grid."""
        if not USE_NEW_GRID or self._v2_dyn_grid is None:
            return
        refresh_start = time.perf_counter()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            from lark_pro.views.presenter import build_footer_row, build_rows
            if hasattr(self, "lbl_table_hint"):
                self.lbl_table_hint.setText("正在应用筛选...")
                self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                QApplication.processEvents()
            # is_cost_summary 必须在 records is None 与否两条分支前定义；
            # _v2_apply_filters 会显式传入 survivors（非 None），此时仍要根据
            # 当前视角决定是否再做一次 summary 兜底过滤。早期版本把定义放在
            # `if records is None:` 内部，导致组合筛选 → records 已经传入时
            # 触发 UnboundLocalError，外层 try/except 吞掉异常，数据展示栏
            # 维持上一次的内容，看起来像“筛选不起作用”。
            try:
                from lark_pro.views.grid_columns import ViewMode as _GridViewMode
                is_cost_summary = self._v2_view_mode == _GridViewMode.COST_SUMMARY
            except Exception:
                is_cost_summary = False
            if records is None:
                if is_cost_summary:
                    records = [r for r in self._lark_pro_records if self._v2_summary_record_allowed(r)]
                elif self._v2_filtered_ids is None:
                    records = list(self._lark_pro_records)
                else:
                    records = [r for r in self._lark_pro_records if r.record_id in self._v2_filtered_ids]
            if is_cost_summary:
                records = [r for r in records if self._v2_summary_record_allowed(r)]
            split_engine = self._lark_pro_split_engine
            cost_codes = self._lark_pro_cost_codes
            if split_engine is None or cost_codes is None:
                self._v2_dyn_grid.set_rows([])
                return
            t0 = time.perf_counter()
            self._v2_ensure_splits_for_records(records)
            self._v2_perf("v2_refresh.ensure_splits", t0, records=len(records))
            if hasattr(self, "lbl_table_hint"):
                self.lbl_table_hint.setText("正在渲染数据展示栏...")
                self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                QApplication.processEvents()
            truncated = False
            warn_too_many = len(records) > self.V2_GRID_WARN_RECORD_COUNT
            # Fix 4: when the user has actively narrowed by project, only show
            # the L2 / L3 sub-rows whose project matches. If a record only has
            # one matching child, also hide its aggregate L1 so the column
            # cleanly shows the single project.
            t0 = time.perf_counter()
            hide_split_ids = self._v2_compute_project_hide_ids(records)
            parent_split_ids = set(split_engine.rows_to_hide_when_split_hidden())
            # ?????? (toolbar toggle, bullet ?): hide L1 + parent L2's.
            if self._v2_hide_split_rows:
                hide_split_ids = set(hide_split_ids)
                hide_split_ids.update(parent_split_ids)
            else:
                # When explicitly showing split parents, project-filter collapse
                # must not keep aggregate parent rows hidden.
                hide_split_ids = set(hide_split_ids) - parent_split_ids
            # Phase 5.1/5.4 — pull contract aggregations from the engine so
            # the presenter can fill contract-band cells. Falls back to {}
            # when no contracts have been assigned yet (legacy / first-run).
            self._v2_perf("v2_refresh.hide_ids", t0, hide=len(hide_split_ids))
            contracts_by_row = self._v2_build_contracts_by_row(split_engine, records)
            budgets = self._v2_load_budgets()
            user_modified_cells = self._v2_user_modified_cells()
            adjustment_logs = self._v2_adjustment_logs()
            external_costs = self._v2_load_external_costs()
            analysis_overrides = self._v2_analysis_overrides()
            is_cost_summary = getattr(self._v2_view_mode, "value", "") == "cost_summary"
            cache_key = None
            if is_cost_summary:
                cache_key = (
                    len(records),
                    sum(int(getattr(r, "record_id", 0) or 0) for r in records),
                    len(getattr(split_engine, "all_rows", {}) or {}),
                    len(contracts_by_row),
                    len(budgets),
                    len(external_costs),
                    len(analysis_overrides),
                    getattr(self, "_v2_project_alias_version", 0),
                    tuple(sorted(self._v2_summary_flow_types or set())),
                    tuple(sorted(self._v2_summary_statuses or set())),
                    tuple(sorted(self._v2_load_summary_project_filter(), key=str.casefold)),
                    tuple(sorted((self._v2_get_cost_summary_token_overrides() or {}).items())),
                )
            cached = getattr(self, "_v2_cost_summary_cache", None)
            # 多项目矩阵视角:用户在 ProjectFilterWidget 选了 >=2 项目并切换到
            # 供应商 / 指标 / 合约 / 科目视角时,直接走 build_matrix_rows()
            # + Grid.set_matrix_columns(),跳过常规 build_rows + set_view_mode 路径。
            matrix_projects = self._v2_matrix_eligible_projects()
            if matrix_projects:
                from lark_pro.views.grid_columns import build_matrix_columns
                from lark_pro.views.presenter import build_matrix_rows
                expanded = set(self._v2_matrix_expanded_for_mode())
                # 过滤掉已经不存在于当前选中项目集合的展开记录。
                expanded &= set(matrix_projects)
                detail_keys = self._v2_matrix_detail_keys_for_mode()
                cols, groups = build_matrix_columns(
                    self._v2_view_mode, matrix_projects,
                    expanded_projects=expanded,
                    detail_keys=detail_keys,
                )
                # 新语义: 矩阵列对应 ProjectFilter 的 chip groups, 不再依赖
                # canonical project_id; 列名即 group.label。
                matrix_groups = self._v2_matrix_groups()
                t0 = time.perf_counter()
                rows = build_matrix_rows(
                    records, split_engine, cost_codes,
                    view_mode=self._v2_view_mode,
                    project_names=matrix_projects,
                    contracts_by_row=contracts_by_row,
                    budgets=budgets,
                    analysis_overrides=analysis_overrides,
                    external_costs=external_costs,
                    hide_split_row_ids=hide_split_ids,
                    vendor_resolver=self._v2_vendor_resolver(),
                    project_resolver=self._v2_project_resolver(),
                    project_groups=matrix_groups,
                )
                self._v2_perf("v2_refresh.build_matrix_rows", t0, rows=len(rows), records=len(records))
                # 矩阵模式：自动冻结锚定列（vendor_id/supplier_name 等主维度），
                # 但不污染用户在普通模式下的 frozen_count 设置。
                anchor_count = self._v2_matrix_anchor_count()
                # 同步状态条文案，加"(矩阵锚定)"后缀。
                fs = getattr(self, "_v2_freeze_status", None)
                if fs is not None and anchor_count:
                    fs.setText(f"已冻结左侧 {anchor_count} 列 (矩阵锚定)")
                    fs.setStyleSheet("color: #107c41; font-weight: bold;")
                # 脚部合计行由列内自带,故清空 footer。
                self._v2_base_grid_rows = list(rows)
                rows = self._v2_apply_header_filters_to_rows(rows)
                t0 = time.perf_counter()
                self._v2_dyn_grid.apply_state(
                    rows=rows,
                    footer=None,
                    matrix_columns=cols,
                    matrix_groups=groups,
                    frozen_count=anchor_count,
                    collapsed_groups=set(),
                )
                self._v2_perf("v2_refresh.grid_apply", t0, rows=len(rows), matrix=1)
                self._v2_update_header_markers()
                self._v2_update_grid_summary_bar(records, rows)
                self._v2_update_matrix_ui(matrix_active=True, matrix_projects=matrix_projects)
                print(f"[v2_grid] 矩阵渲染 {len(rows)} 行 / 项目 {len(matrix_projects)} 个 / 输入 {len(records)} 条 record，视角={self._v2_view_mode}")
                if hasattr(self, "lbl_table_hint"):
                    self.lbl_table_hint.setText(
                        f"多项目矩阵模式：共 {len(matrix_projects)} 个项目并列展示。"
                        f"点击项目列头 +/- 可展开/折叠该项目明细列。"
                    )
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                self._v2_perf("v2_refresh.total", refresh_start, rows=len(rows), records=len(records))
                return
            if is_cost_summary and cached and cached.get("key") == cache_key:
                rows = list(cached.get("rows") or [])
            else:
                t0 = time.perf_counter()
                rows = build_rows(
                    records,
                    split_engine,
                    cost_codes,
                    view_mode=self._v2_view_mode,
                    contracts_by_row=contracts_by_row,
                    budgets=budgets,
                    external_costs=external_costs,
                    download_status=getattr(self, "_v2_download_status_by_record", {}),
                    hide_split_row_ids=hide_split_ids,
                    flow_group_by_cost_code=self._v2_flow_group_by_cost_code,
                    user_modified_cells=user_modified_cells,
                    adjustment_logs=adjustment_logs,
                    analysis_overrides=analysis_overrides,
                    metric_mode=getattr(self, "_v2_metric_mode", "unit_price"),
                    project_resolver=self._v2_project_resolver(),
                    vendor_resolver=self._v2_vendor_resolver(),
                    cost_summary_token_overrides=self._v2_get_cost_summary_token_overrides(),
                )
                self._v2_perf(
                    "v2_refresh.build_rows",
                    t0,
                    rows=len(rows),
                    records=len(records),
                    view=getattr(self._v2_view_mode, "value", self._v2_view_mode),
                )
                if is_cost_summary:
                    self._v2_cost_summary_cache = {"key": cache_key, "rows": list(rows)}
            if is_cost_summary:
                rows = self._v2_filter_cost_summary_rows(rows)
            self._v2_base_grid_rows = list(rows)
            rows = self._v2_apply_header_filters_to_rows(rows)
            try:
                from lark_pro.views.grid_columns import visible_columns
                footer = build_footer_row(
                    rows,
                    visible_columns(self._v2_view_mode, self._v2_hidden_keys),
                    self._v2_view_mode,
                )
            except Exception as e:
                print(f"footer build warning: {e}")
                footer = None
            mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
            frozen_count = int((getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0)
            t0 = time.perf_counter()
            self._v2_dyn_grid.apply_state(
                rows=rows,
                footer=footer,
                mode=self._v2_view_mode,
                hidden_keys=self._v2_hidden_keys,
                frozen_count=frozen_count,
                collapsed_groups=self._v2_collapsed_groups_for_mode(),
            )
            self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
            self._v2_perf("v2_refresh.grid_apply", t0, rows=len(rows), matrix=0)
            self._v2_update_header_markers()
            self._v2_update_grid_summary_bar(records, rows)
            self._v2_update_matrix_ui(matrix_active=False)
            # 项目 5: 调试日志确认数据流（首次启动空白排查使用）。
            print(f"[v2_grid] 渲染 {len(rows)} 行 / 输入 {len(records)} 条 record，视角={self._v2_view_mode}")
            self._v2_perf("v2_refresh.total", refresh_start, rows=len(rows), records=len(records))
            if hasattr(self, "lbl_table_hint"):
                if warn_too_many:
                    self.lbl_table_hint.setText(
                        f"当前显示 {len(records):,} 条筛选后记录（{len(rows):,} 行）；"
                        f"超过 {self.V2_GRID_WARN_RECORD_COUNT:,} 条时建议进一步收窄筛选条件。"
                    )
                    self.lbl_table_hint.setStyleSheet(
                        "color: #d93025; font-weight: bold;"
                    )
                else:
                    self.lbl_table_hint.setText("")
                    self.lbl_table_hint.setStyleSheet("")
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"_v2_refresh_grid error: {e}")
        finally:
            try:
                QApplication.restoreOverrideCursor()
            except Exception:
                pass

    def _v2_user_modified_cells(self):
        return self._v2_cached_refresh_input("user_modified_cells", self._v2_user_modified_cells_uncached)

    def _v2_user_modified_cells_uncached(self):
        if self._lark_pro_db is None:
            return set()
        try:
            from lark_pro.db import CellStateDAO
            return {
                (record_id, column)
                for (record_id, column), override in CellStateDAO(self._lark_pro_db).all_overrides().items()
                if getattr(override, "is_user_modified", False)
            }
        except Exception as e:
            print(f"user modified cell lookup warning: {e}")
            return set()

    def _v2_adjustment_logs(self):
        return self._v2_cached_refresh_input("adjustment_logs", self._v2_adjustment_logs_uncached)

    def _v2_adjustment_logs_uncached(self):
        if self._lark_pro_db is None:
            return {}
        try:
            from lark_pro.db import AdjustmentLogDAO
            return AdjustmentLogDAO(self._lark_pro_db).effective_by_row()
        except Exception as e:
            print(f"adjustment log lookup warning: {e}")
            return {}

    def _v2_current_user_name(self) -> str:
        try:
            return os.getlogin() or os.environ.get("COMPUTERNAME") or os.environ.get("USERNAME") or "?????"
        except Exception:
            return os.environ.get("COMPUTERNAME") or os.environ.get("USERNAME") or "?????"

    def _v2_split_cell_value(self, split_row, col_key: str) -> str:
        if split_row is None:
            return ""
        if col_key == "split_amount":
            try:
                return f"{float(split_row.split_amount or 0.0):.2f}"
            except Exception:
                return str(split_row.split_amount or "")
        if col_key == "project_name":
            return str(getattr(split_row, "project_name", "") or "")
        if col_key == "sw_cost_code":
            return str(getattr(split_row, "cost_code", "") or "")
        return ""

    def _v2_log_adjustment(
        self, *, record_id: int, row_id: str, column_key: str,
        original_value, old_value, new_value, action: str = "cell"
    ) -> None:
        if self._lark_pro_db is None:
            return
        try:
            from lark_pro.db import AdjustmentLogDAO
            AdjustmentLogDAO(self._lark_pro_db).append(
                record_id=int(record_id),
                row_id=row_id or str(record_id),
                column_key=str(column_key or ""),
                original_value="" if original_value is None else str(original_value),
                old_value="" if old_value is None else str(old_value),
                new_value="" if new_value is None else str(new_value),
                user_name=self._v2_current_user_name(),
                action=action,
            )
        except Exception as e:
            print(f"adjustment log append warning: {e}")

    def _v2_ensure_splits_for_records(self, records) -> None:
        """Compute and persist split rows only for the currently visible records."""
        engine = self._lark_pro_split_engine
        if engine is None or not records:
            return
        missing = [r for r in records if r.record_id not in engine.rows_by_record]
        if not missing:
            return
        dialog = None
        if len(missing) >= 50:
            dialog = QProgressDialog("正在拆分计算 0 / 0", "", 0, len(missing), self)
            dialog.setWindowTitle("正在准备数据展示栏")
            dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
            dialog.setMinimumDuration(300)
            dialog.setCancelButton(None)
            dialog.setValue(0)
            dialog.show()
        changed_ids = []
        for idx, rec in enumerate(missing, start=1):
            try:
                engine.auto_split(rec)
                changed_ids.append(rec.record_id)
            except Exception as e:
                print(f"lazy auto_split failed for record_id={rec.record_id}: {e}")
            if dialog is not None and (idx == 1 or idx == len(missing) or idx % 20 == 0):
                dialog.setLabelText(f"正在拆分计算 {idx:,} / {len(missing):,}")
                dialog.setValue(idx)
                QApplication.processEvents()
        cache = self._lark_pro_split_cache
        excel_path = (
            getattr(self, "_lark_pro_excel_path", None)
            or getattr(self, "excel_path", "")
        )
        if cache is None or not excel_path:
            return
        try:
            fingerprint = self._lark_pro_split_fingerprint
            if not fingerprint:
                status = cache.status(excel_path)
                fingerprint = status.fingerprint
                self._lark_pro_split_fingerprint = fingerprint
            if fingerprint and changed_ids:
                if dialog is not None:
                    dialog.setLabelText("正在写入拆分缓存...")
                    dialog.setValue(len(missing))
                    QApplication.processEvents()
                cache.update_for_records(excel_path, engine, changed_ids)
        except Exception as e:
            print(f"lazy split cache write warning: {e}")
        finally:
            if dialog is not None:
                dialog.setValue(len(missing))
                dialog.close()

    def _v2_on_view_mode_changed(self, mode=None):
        """Switch between 流程视角 / 合约视角 / 科目视角. ``mode`` is a
        ViewMode value (passed from TopToolbar dispatcher) or None to cycle."""
        if not USE_NEW_GRID or self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        try:
            from lark_pro.views.grid_columns import ViewMode
            if mode is None:
                # Cycle through the common workbook views.
                cycle = [
                    ViewMode.COST_SUMMARY, ViewMode.FLOW, ViewMode.CONTRACT, ViewMode.COST_CODE,
                    ViewMode.SUPPLIER, ViewMode.METRICS, ViewMode.FEE_CATEGORY,
                ]
                try:
                    idx = cycle.index(self._v2_view_mode)
                except ValueError:
                    idx = 0
                mode = cycle[(idx + 1) % len(cycle)]
            if mode == self._v2_view_mode:
                return
            # 视角切换默认退出成本汇总钻取（_v2_open_cost_summary_project 流程会
            # 通过 _v2_suppress_project_default_view 抑制这里的清理）。
            if not getattr(self, "_v2_suppress_project_default_view", False):
                self._v2_summary_drilldown_active = False
            self._v2_remember_hidden_keys_for_mode()
            self._v2_remember_header_state_for_mode()
            self._v2_remember_frozen_count_for_mode()
            self._v2_view_mode = mode
            self._v2_hidden_keys = self._v2_hidden_keys_for_mode(mode)
            self._v2_load_header_state_for_mode(mode)
            self._v2_update_flow_group_cost_button()
            self._v2_update_metric_mode_button()
            self._v2_update_subject_group_buttons()
            self._v2_refresh_grid()
            # Keep TopToolbar toggle in sync (avoid recursion via blockSignals).
            if self._v2_top_toolbar is not None:
                self._v2_top_toolbar.set_view_mode(mode.value)
            self._v2_set_home_view_mode(mode.value)
        except Exception as e:
            print(f"_v2_on_view_mode_changed error: {e}")

    def _v2_update_flow_group_cost_button(self) -> None:
        btn = getattr(self, "_v2_flow_group_cost_btn", None)
        if btn is None:
            return
        try:
            from lark_pro.views.grid_columns import ViewMode
            is_flow = self._v2_view_mode == ViewMode.FLOW
        except Exception:
            is_flow = False
        btn.setVisible(is_flow)
        btn.blockSignals(True)
        btn.setChecked(bool(self._v2_flow_group_by_cost_code))
        btn.blockSignals(False)

    def _v2_on_flow_group_cost_toggled(self, checked: bool) -> None:
        self._v2_flow_group_by_cost_code = bool(checked)
        self._v2_refresh_grid()

    def _v2_update_metric_mode_button(self) -> None:
        btn = getattr(self, "_v2_metric_mode_btn", None)
        if btn is None:
            return
        try:
            from lark_pro.views.grid_columns import ViewMode
            is_metrics = self._v2_view_mode == ViewMode.METRICS
        except Exception:
            is_metrics = False
        btn.setVisible(is_metrics)
        btn.blockSignals(True)
        is_area = getattr(self, "_v2_metric_mode", "unit_price") == "area"
        btn.setChecked(is_area)
        btn.setText("指标：单方" if is_area else "指标：单价")
        btn.blockSignals(False)

    def _v2_on_metric_mode_toggled(self, checked: bool) -> None:
        self._v2_metric_mode = "area" if checked else "unit_price"
        self._v2_hidden_keys = self._v2_hidden_keys_for_mode(self._v2_view_mode)
        self._v2_update_metric_mode_button()
        self._v2_refresh_grid()

    def _v2_update_subject_group_buttons(self) -> None:
        # 折叠/展开/预算栏按钮已被表头 +/- 图标取代，这里仅保留接口避免调用方报错。
        return

    def _v2_column_keys_for_group(self, group_id: str, mode=None) -> list:
        try:
            from lark_pro.views.grid_columns import COLUMNS
            target_mode = mode or self._v2_view_mode
            return [
                c.key for c in COLUMNS
                if c.group_id == group_id and c.visible_in(target_mode)
            ]
        except Exception:
            return []

    def _v2_current_column_group_id(self) -> str:
        if self._v2_dyn_grid is None:
            return ""
        try:
            ix = self._v2_dyn_grid.currentIndex()
            if not ix.isValid():
                return ""
            cols = self._v2_dyn_grid.grid_model().columns()
            if 0 <= ix.column() < len(cols):
                return cols[ix.column()].group_id
        except Exception:
            return ""
        return ""

    def _v2_on_group_toggle(self, group_id: str) -> None:
        """处理 Excel 风格列组 +/- 折叠/展开。

        - 折叠：把该组除首列外的所有列加入 hidden_keys，并记录到当前视角的
          ``_v2_collapsed_groups_by_mode``。
        - 展开：把该组所有列从 hidden_keys 中移除，并从折叠集中移除。
        - 多项目矩阵下点击项目列头 +/- 走 _v2_toggle_matrix_project,
          切换该项目的关键金额列/全部明细列。
        """
        if not group_id or self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        # 矩阵模式下:matrix_proj_<N> 切换该项目的展开/折叠;其它矩阵组(锚定/合计)
        # 暂不响应 toggle,以免误折叠主维度列。
        try:
            from lark_pro.views.grid_columns import (
                is_matrix_group_id, parse_matrix_project_group_id,
            )
            if is_matrix_group_id(group_id):
                proj_idx = parse_matrix_project_group_id(group_id)
                if proj_idx is not None:
                    self._v2_toggle_matrix_project(proj_idx)
                return
        except Exception as e:
            print(f"_v2_on_group_toggle matrix dispatch warning: {e}")
        try:
            keys = self._v2_column_keys_for_group(group_id)
            if not keys:
                return
            mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
            collapsed_map = getattr(self, "_v2_collapsed_groups_by_mode", None)
            if collapsed_map is None:
                collapsed_map = {}
                self._v2_collapsed_groups_by_mode = collapsed_map
            collapsed_set = set(collapsed_map.get(mode_key, set()))
            hidden = set(self._v2_hidden_keys or set())
            if group_id in collapsed_set:
                hidden.difference_update(keys)
                collapsed_set.discard(group_id)
            else:
                # 至少保留首列以便表头 +/- 仍然可点击。
                hidden.update(k for k in keys[1:])
                collapsed_set.add(group_id)
            self._v2_hidden_keys = hidden
            collapsed_map[mode_key] = collapsed_set
            self._v2_collapsed_groups_by_mode = collapsed_map
            if not self._v2_apply_grid_column_state_only():
                self._v2_refresh_grid()
            self._v2_persist_hidden_keys()
            self._v2_persist_collapsed_groups()
        except Exception as e:
            print(f"_v2_on_group_toggle warning: {e}")

    def _v2_apply_grid_column_state_only(self) -> bool:
        """Apply hidden/frozen/collapsed column state without rebuilding rows."""
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return False
        base_rows = getattr(self, "_v2_base_grid_rows", None)
        if base_rows is None:
            return False
        try:
            from lark_pro.views.presenter import build_footer_row
            from lark_pro.views.grid_columns import visible_columns
            rows = self._v2_apply_header_filters_to_rows(list(base_rows))
            mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
            frozen_count = int((getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0)
            cols = visible_columns(self._v2_view_mode, self._v2_hidden_keys)
            footer = build_footer_row(rows, cols, self._v2_view_mode)
            start = time.perf_counter()
            self._v2_dyn_grid.apply_state(
                rows=rows,
                footer=footer,
                mode=self._v2_view_mode,
                hidden_keys=self._v2_hidden_keys,
                frozen_count=frozen_count,
                collapsed_groups=self._v2_collapsed_groups_for_mode(),
            )
            self._v2_perf("v2_column_state_only", start, rows=len(rows))
            self._v2_update_header_markers()
            self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
            return True
        except Exception as e:
            print(f"_v2_apply_grid_column_state_only warning: {e}")
            return False

    def _v2_collapsed_groups_for_mode(self, mode=None) -> set:
        mode = mode or self._v2_view_mode
        if mode is None:
            return set()
        key = getattr(mode, "value", str(mode))
        return set((getattr(self, "_v2_collapsed_groups_by_mode", {}) or {}).get(key, set()))

    # ---- 多项目矩阵视角 ----------------------------------------------------
    def _v2_matrix_eligible_projects(self) -> list:
        """当前视角是否进入多项目矩阵模式;返回列名列表 (即每列的显示标签),
        不满足时返回 []。

        新语义 (用户最新需求):
        - 矩阵的"列"对应 ProjectFilterWidget 里用户分批次「添加筛选项目」生成
          的每一个 FilterGroup; 每个 group 一列, 列名 = group.label。
        - 当用户没有分批次 (只有 0 或 1 个 group) 时, 不进入矩阵。
        - 成本汇总钻取 / 项目钻取 / 用户禁用矩阵时, 不进入矩阵。
        """
        try:
            from lark_pro.views.grid_columns import is_matrix_supported
        except Exception:
            return []
        if self._v2_view_mode is None or not is_matrix_supported(self._v2_view_mode):
            return []
        if getattr(self, "_v2_summary_drilldown_active", False):
            return []
        if str(getattr(self, "_v2_project_drilldown_key", "") or ""):
            return []
        if self._v2_project_filter is None:
            return []
        try:
            state = self._v2_project_filter.state()
        except Exception:
            return []
        # 用户禁用矩阵时，即使条件满足也返回 []
        mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        disabled = (getattr(self, "_v2_matrix_disabled_by_mode", {}) or {}).get(mode_key, False)
        if disabled:
            return []
        groups = [g for g in (getattr(state, "groups", []) or []) if g.members]
        if len(groups) >= 2:
            return [g.label for g in groups]
        return []

    def _v2_matrix_groups(self) -> list:
        """返回当前矩阵列对应的 (label, members_set) 列表; 矩阵未激活时返回 []。"""
        if self._v2_project_filter is None:
            return []
        try:
            state = self._v2_project_filter.state()
        except Exception:
            return []
        return [
            (g.label, set(g.members))
            for g in (getattr(state, "groups", []) or [])
            if g.members
        ]

    def _v2_matrix_canonical_projects(self, raw_names) -> list:
        """把用户在 ProjectFilter 里选中的 raw 名称按 ProjectResolver canonical
        归并，返回去重后的展示名列表（按 casefold 排序）。

        - 解析得到 canonical key 优先用 ``project_id``；解析失败 / unmatched
          则退回 ``casefold(raw_name)`` 作为 key，确保不会误并未识别的名字。
        - 每个 canonical key 选择最长的 raw 名字作为展示名，便于在矩阵列头
          看清完整地址（避免 "2 lowery" 这种短形式覆盖 "2 lowery dr"）。
        """
        try:
            resolver = self._v2_project_resolver()
        except Exception:
            resolver = None
        canonical_to_display: dict = {}
        for raw in raw_names:
            canonical = None
            if resolver is not None:
                try:
                    res = resolver.resolve_token(raw)
                    if res and getattr(res, "project_id", ""):
                        canonical = res.project_id.upper()
                    elif res and getattr(res, "project_name", ""):
                        canonical = res.project_name.casefold()
                except Exception:
                    canonical = None
            if not canonical:
                canonical = raw.casefold()
            cur = canonical_to_display.get(canonical)
            if cur is None or len(raw) > len(cur):
                canonical_to_display[canonical] = raw
        return sorted(canonical_to_display.values(), key=str.casefold)

    def _v2_matrix_expanded_for_mode(self, mode=None) -> set:
        mode = mode or self._v2_view_mode
        if mode is None:
            return set()
        key = getattr(mode, "value", str(mode))
        return set((getattr(self, "_v2_matrix_expanded_by_mode", {}) or {}).get(key, set()))

    def _v2_toggle_matrix_project(self, project_index: int) -> None:
        """点击矩阵项目列组的 +/- 时调用:切换该项目的展开/折叠状态。"""
        if self._v2_view_mode is None:
            return
        matrix_projects = self._v2_matrix_eligible_projects()
        if project_index < 0 or project_index >= len(matrix_projects):
            return
        name = matrix_projects[project_index]
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        store = getattr(self, "_v2_matrix_expanded_by_mode", None)
        if store is None:
            store = {}
            self._v2_matrix_expanded_by_mode = store
        expanded = set(store.get(key, set()))
        if name in expanded:
            expanded.discard(name)
        else:
            expanded.add(name)
        store[key] = expanded
        self._v2_matrix_expanded_by_mode = store
        try:
            self._v2_persist_matrix_expanded()
        except Exception as e:
            print(f"_v2_persist_matrix_expanded warning: {e}")
        self._v2_refresh_grid()

    def _v2_persist_matrix_expanded(self) -> None:
        if getattr(self, "_lark_pro_cache", None) is None:
            return
        try:
            payload = {
                k: sorted(v)
                for k, v in (getattr(self, "_v2_matrix_expanded_by_mode", {}) or {}).items()
                if v
            }
            self._lark_pro_cache.set_user_pref("matrix_expanded_by_mode", payload)
        except Exception as e:
            print(f"_v2_persist_matrix_expanded set_user_pref warning: {e}")

    # ---- 矩阵开关 / 批量展开折叠 / 自定义明细列 -----------------------------
    def _v2_toggle_matrix_disabled(self) -> None:
        """切换当前视角的矩阵启用 / 禁用状态。"""
        if self._v2_view_mode is None:
            return
        try:
            from lark_pro.views.grid_columns import is_matrix_supported
            if not is_matrix_supported(self._v2_view_mode):
                return
        except Exception:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        store = getattr(self, "_v2_matrix_disabled_by_mode", None) or {}
        store[key] = not bool(store.get(key, False))
        self._v2_matrix_disabled_by_mode = store
        try:
            self._v2_persist_matrix_disabled()
        except Exception as e:
            print(f"persist matrix_disabled warning: {e}")
        self._v2_refresh_grid()

    def _v2_matrix_expand_all(self) -> None:
        """把当前视角的矩阵所有项目都加入"已展开"集合。"""
        if self._v2_view_mode is None:
            return
        # 这里临时清掉 disabled 标记的影响：用 raw canonical 列表，不需要矩阵真激活
        try:
            from lark_pro.views.grid_columns import is_matrix_supported
            if not is_matrix_supported(self._v2_view_mode):
                return
        except Exception:
            return
        if self._v2_project_filter is None:
            return
        try:
            state = self._v2_project_filter.state()
        except Exception:
            return
        raw_names = [
            str(n or "").strip()
            for n in (getattr(state, "selected_names", set()) or set())
            if str(n or "").strip()
        ]
        if not raw_names:
            return
        canon = self._v2_matrix_canonical_projects(raw_names)
        if not canon:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        store = getattr(self, "_v2_matrix_expanded_by_mode", None) or {}
        store[key] = set(canon)
        self._v2_matrix_expanded_by_mode = store
        try:
            self._v2_persist_matrix_expanded()
        except Exception as e:
            print(f"persist matrix_expanded warning: {e}")
        self._v2_refresh_grid()

    def _v2_matrix_collapse_all(self) -> None:
        if self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        store = getattr(self, "_v2_matrix_expanded_by_mode", None) or {}
        store[key] = set()
        self._v2_matrix_expanded_by_mode = store
        try:
            self._v2_persist_matrix_expanded()
        except Exception as e:
            print(f"persist matrix_expanded warning: {e}")
        self._v2_refresh_grid()

    def _v2_matrix_detail_keys_for_mode(self, mode=None) -> list:
        """返回当前视角下矩阵展开态使用的明细列 key 列表。"""
        try:
            from lark_pro.views.grid_columns import MATRIX_DETAIL_KEYS
        except Exception:
            return []
        mode = mode or self._v2_view_mode
        if mode is None:
            return []
        key = getattr(mode, "value", str(mode))
        custom = (getattr(self, "_v2_matrix_detail_keys_by_mode", {}) or {}).get(key)
        if custom is None:
            return list(MATRIX_DETAIL_KEYS.get(mode, []))
        # 空列表 = 用户明确选择"无明细"
        return list(custom)

    def _v2_open_matrix_detail_dialog(self) -> None:
        """打开矩阵展开态明细列设置对话框。"""
        if self._v2_view_mode is None:
            QMessageBox.information(self, "矩阵设置", "请先选择数据视角。")
            return
        try:
            from lark_pro.views.grid_columns import (
                MATRIX_DETAIL_AVAILABLE, MATRIX_DETAIL_KEYS, COLUMN_BY_KEY,
                is_matrix_supported,
            )
        except Exception as e:
            QMessageBox.warning(self, "矩阵设置", f"无法加载矩阵列定义：{e}")
            return
        if not is_matrix_supported(self._v2_view_mode):
            QMessageBox.information(self, "矩阵设置", "当前视角不支持矩阵展示。")
            return
        available = MATRIX_DETAIL_AVAILABLE.get(self._v2_view_mode, [])
        if not available:
            QMessageBox.information(self, "矩阵设置", "当前视角暂无可配置的明细列。")
            return
        current = set(self._v2_matrix_detail_keys_for_mode())
        dlg = QDialog(self)
        dlg.setWindowTitle("矩阵展开态明细列设置")
        dlg.resize(520, 480)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            "勾选你希望在点击项目列头『＋』时展开显示的明细列。\n"
            "未勾选的列在折叠态保持隐藏（折叠态固定显示『流程金额』『流程拆分金额』）。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#5f6368;background:#f1f3f4;border-radius:4px;padding:6px;")
        layout.addWidget(hint)
        list_widget = QListWidget(dlg)
        for col_key, label in available:
            src = COLUMN_BY_KEY.get(col_key)
            display = label or (src.label if src else col_key)
            item = QListWidgetItem(f"{display}  [{col_key}]", list_widget)
            item.setData(Qt.ItemDataRole.UserRole, col_key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if col_key in current else Qt.CheckState.Unchecked
            )
        layout.addWidget(list_widget, 1)
        btns = QHBoxLayout()
        btn_default = QPushButton("恢复默认", dlg)
        btn_cancel = QPushButton("取消", dlg)
        btn_ok = QPushButton("确认", dlg)
        btn_ok.setStyleSheet(
            "QPushButton { background:#107c41; color:white; font-weight:bold;"
            " border:1px solid #0e6e3a; border-radius:4px; padding:6px 14px; }"
            "QPushButton:hover { background:#0e6e3a; }"
        )

        def apply_default():
            defaults = set(MATRIX_DETAIL_KEYS.get(self._v2_view_mode, []))
            for i in range(list_widget.count()):
                it = list_widget.item(i)
                it.setCheckState(
                    Qt.CheckState.Checked if it.data(Qt.ItemDataRole.UserRole) in defaults
                    else Qt.CheckState.Unchecked
                )

        btn_default.clicked.connect(apply_default)
        btn_cancel.clicked.connect(dlg.reject)
        btn_ok.clicked.connect(dlg.accept)
        btns.addWidget(btn_default)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        layout.addLayout(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = []
        for i in range(list_widget.count()):
            it = list_widget.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                chosen.append(it.data(Qt.ItemDataRole.UserRole))
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        store = getattr(self, "_v2_matrix_detail_keys_by_mode", None) or {}
        store[key] = chosen
        self._v2_matrix_detail_keys_by_mode = store
        try:
            self._v2_persist_matrix_detail_keys()
        except Exception as e:
            print(f"persist matrix_detail_keys warning: {e}")
        self._v2_refresh_grid()

    def _v2_matrix_anchor_count(self, mode=None) -> int:
        try:
            from lark_pro.views.grid_columns import MATRIX_ANCHOR_KEYS
        except Exception:
            return 0
        mode = mode or self._v2_view_mode
        return len(MATRIX_ANCHOR_KEYS.get(mode, []))

    def _v2_update_matrix_ui(self, *, matrix_active: bool, matrix_projects=None) -> None:
        """刷新工具栏中矩阵相关 widget 的状态（按钮可见性 + 状态徽章文案）。"""
        matrix_projects = matrix_projects or []
        try:
            from lark_pro.views.grid_columns import is_matrix_supported
        except Exception:
            is_matrix_supported = lambda _m: False  # noqa: E731
        mode = self._v2_view_mode
        mode_key = getattr(mode, "value", str(mode)) if mode else ""
        supported = bool(mode and is_matrix_supported(mode))
        disabled = bool((getattr(self, "_v2_matrix_disabled_by_mode", {}) or {}).get(mode_key, False))
        # 判断"如果不禁用是否本来就能进入矩阵"——根据当前已选 canonical 项目数推断
        eligible_count = 0
        try:
            if supported and self._v2_project_filter is not None:
                state = self._v2_project_filter.state()
                raw = [n for n in (state.selected_names or set()) if str(n or "").strip()]
                eligible_count = len(self._v2_matrix_canonical_projects(raw))
        except Exception:
            eligible_count = 0

        btn = getattr(self, "_v2_matrix_btn", None)
        if btn is not None:
            btn.setVisible(supported)
        toggle_action = getattr(self, "_v2_matrix_toggle_action", None)
        if toggle_action is not None:
            toggle_action.setEnabled(supported and eligible_count >= 2)
            toggle_action.blockSignals(True)
            toggle_action.setChecked(disabled)
            toggle_action.blockSignals(False)
            toggle_action.setText(
                "重新启用横向矩阵模式" if disabled else "退出横向矩阵模式"
            )

        label = getattr(self, "_v2_matrix_status", None)
        if label is None:
            return
        if not supported:
            label.setText("矩阵：当前视角不支持")
            label.setStyleSheet("color:#9e9e9e;")
            label.setToolTip("仅供应商 / 指标 / 合约 / 科目视角支持多项目矩阵展示。")
            return
        if matrix_active:
            label.setText(f"矩阵：{len(matrix_projects)} 个项目并列")
            label.setStyleSheet("color:#107c41;font-weight:bold;")
            label.setToolTip(
                "已激活多项目矩阵：" + "、".join(matrix_projects[:6])
                + ("…" if len(matrix_projects) > 6 else "")
            )
            return
        if disabled and eligible_count >= 2:
            label.setText("矩阵：已手动关闭")
            label.setStyleSheet("color:#e8710a;font-weight:bold;")
            label.setToolTip(
                f"满足条件 ({eligible_count} 个 canonical 项目),但你已手动退出矩阵；"
                "通过『矩阵 ▾』菜单可重新启用。"
            )
            return
        if eligible_count >= 2:
            label.setText(f"矩阵：未启用 (待激活,{eligible_count} 个项目)")
            label.setStyleSheet("color:#5f6368;")
            label.setToolTip("满足条件但因钻取或汇总场景暂未进入矩阵。")
            return
        label.setText("矩阵：未启用 (需 ≥2 项目)")
        label.setStyleSheet("color:#5f6368;")
        label.setToolTip(
            "矩阵在 ProjectFilter 确认 ≥2 个 canonical 项目时自动激活。"
            "(\"2 lowery\" 与 \"2 lowery dr\" 视为同一个项目)"
        )

    def _v2_restore_matrix_expanded(self) -> None:
        if getattr(self, "_lark_pro_cache", None) is None:
            return
        try:
            payload = self._lark_pro_cache.get_user_pref("matrix_expanded_by_mode") or {}
            self._v2_matrix_expanded_by_mode = {
                str(k): set(v or []) for k, v in payload.items()
            }
        except Exception as e:
            print(f"_v2_restore_matrix_expanded warning: {e}")
        try:
            disabled = self._lark_pro_cache.get_user_pref("matrix_disabled_by_mode") or {}
            self._v2_matrix_disabled_by_mode = {
                str(k): bool(v) for k, v in disabled.items()
            }
        except Exception as e:
            print(f"restore matrix_disabled_by_mode warning: {e}")
        try:
            details = self._lark_pro_cache.get_user_pref("matrix_detail_keys_by_mode") or {}
            self._v2_matrix_detail_keys_by_mode = {
                str(k): list(v or []) for k, v in details.items()
            }
        except Exception as e:
            print(f"restore matrix_detail_keys_by_mode warning: {e}")

    def _v2_persist_matrix_disabled(self) -> None:
        if getattr(self, "_lark_pro_cache", None) is None:
            return
        try:
            payload = {
                k: bool(v)
                for k, v in (getattr(self, "_v2_matrix_disabled_by_mode", {}) or {}).items()
            }
            self._lark_pro_cache.set_user_pref("matrix_disabled_by_mode", payload)
        except Exception as e:
            print(f"_v2_persist_matrix_disabled warning: {e}")

    def _v2_persist_matrix_detail_keys(self) -> None:
        if getattr(self, "_lark_pro_cache", None) is None:
            return
        try:
            payload = {
                k: list(v or [])
                for k, v in (getattr(self, "_v2_matrix_detail_keys_by_mode", {}) or {}).items()
            }
            self._lark_pro_cache.set_user_pref("matrix_detail_keys_by_mode", payload)
        except Exception as e:
            print(f"_v2_persist_matrix_detail_keys warning: {e}")

    # ---- per-user filter persistence ---------------------------------------
    def _v2_persist_active_filters(self) -> None:
        """保存当前的项目/组合/数据源/表头筛选到 user_prefs，按用户隔离。

        热路径只采集 payload 并延迟写入，避免每次筛选同步读写 JSON。
        """
        if getattr(self, "_lark_pro_cache", None) is None:
            return
        try:
            self._v2_pending_active_filters_payload = {
                "project": self._v2_collect_project_filter_payload(),
                "combo": self._v2_collect_combo_filter_payload(),
                "source": self._v2_collect_source_filter_payload(),
                "header": self._v2_collect_header_filter_payload(),
            }
            timer = getattr(self, "_v2_active_filter_persist_timer", None)
            if timer is not None:
                timer.start()
            else:
                self._v2_flush_active_filters()
        except Exception as e:
            print(f"_v2_persist_active_filters warning: {e}")

    def _v2_flush_active_filters(self) -> None:
        payload = getattr(self, "_v2_pending_active_filters_payload", None)
        cache = getattr(self, "_lark_pro_cache", None)
        if cache is None or payload is None:
            return
        try:
            cache.set_user_pref("active_filters", payload)
            self._v2_pending_active_filters_payload = None
        except Exception as e:
            print(f"_v2_flush_active_filters warning: {e}")

    def _v2_collect_project_filter_payload(self) -> dict:
        pf = getattr(self, "_v2_project_filter", None)
        if pf is None:
            return {}
        try:
            state = pf.state()
            return {
                "selected_names": sorted(list(getattr(state, "selected_names", set()) or set())),
                "mode": getattr(state, "mode", ""),
                "match_mode": getattr(state, "match_mode", ""),
            }
        except Exception:
            return {}

    def _v2_collect_combo_filter_payload(self) -> dict:
        cp = getattr(self, "_v2_combo_panel", None)
        if cp is None:
            return {}
        try:
            conds = cp.conditions()
            serialized = []
            for c in conds:
                d_from = getattr(c, "date_from", None)
                d_to = getattr(c, "date_to", None)
                serialized.append({
                    "keys": list(getattr(c, "keys", []) or []),
                    "exclude": bool(getattr(c, "exclude", False)),
                    "all_fields": bool(getattr(c, "all_fields", False)),
                    "terms": list(getattr(c, "terms", []) or []),
                    "date_from": d_from.isoformat() if d_from else "",
                    "date_to": d_to.isoformat() if d_to else "",
                })
            return {
                "conditions": serialized,
                "logic": cp.logic() if hasattr(cp, "logic") else "all",
            }
        except Exception:
            return {}

    def _v2_collect_source_filter_payload(self) -> dict:
        try:
            source_box = getattr(self, "cmb_source_filter", None)
            status_box = getattr(self, "cmb_status_filter", None)
            return {
                "flow_types": list(source_box.checked_data()) if source_box is not None else [],
                "statuses": list(status_box.checked_data()) if status_box is not None else [],
            }
        except Exception:
            return {}

    def _v2_collect_header_filter_payload(self) -> dict:
        """收集表头筛选 + 多级排序（按视角独立）。

        - filters: {mode: {col: spec_dict_or_list}}  仅保留可序列化的值
        - sorts:   {mode: [[col, direction], ...]}    保留添加顺序（多级排序优先级）
        """
        try:
            by_mode_filters = getattr(self, "_v2_header_filters_by_mode", {}) or {}
            filters_out = {}
            for mode_key, filters in by_mode_filters.items():
                serialized = {}
                for col_key, val in (filters or {}).items():
                    if isinstance(val, set):
                        serialized[col_key] = sorted(list(val))
                    elif isinstance(val, (list, tuple)):
                        serialized[col_key] = list(val)
                    elif isinstance(val, dict):
                        serialized[col_key] = val
                    else:
                        # FilterSpec 等不可 JSON 化的对象跳过；下次启动时由
                        # 列 header 重新触发筛选弹窗即可。
                        continue
                if serialized:
                    filters_out[str(mode_key)] = serialized
            by_mode_sorts = getattr(self, "_v2_header_sorts_by_mode", {}) or {}
            sorts_out = {}
            for mode_key, sorts in by_mode_sorts.items():
                if not sorts:
                    continue
                sorts_out[str(mode_key)] = [[k, v] for k, v in sorts.items()]
            return {"filters": filters_out, "sorts": sorts_out}
        except Exception:
            return {}

    def _v2_restore_active_filters(self) -> None:
        """启动后调用，按持久化的设置还原 4 类筛选。

        仅在首次刷新前调用一次。调用顺序：先恢复数据源 + 表头筛选 + 组合筛选，
        最后恢复项目筛选（最后一步会触发一次完整 _v2_apply_filters）。
        """
        cache = getattr(self, "_lark_pro_cache", None)
        if cache is None:
            return
        try:
            active = cache.get_user_pref("active_filters", None)
            if not isinstance(active, dict):
                return
            self._v2_restore_source_filter(active.get("source", {}) or {})
            self._v2_restore_header_filter(active.get("header", {}) or {})
            self._v2_restore_combo_filter(active.get("combo", {}) or {})
            self._v2_restore_project_filter(active.get("project", {}) or {})
        except Exception as e:
            print(f"_v2_restore_active_filters warning: {e}")

    def _v2_restore_source_filter(self, payload: dict) -> None:
        def _apply(box, allowed_values):
            if box is None or allowed_values is None:
                return
            allowed = set(allowed_values)
            model = box.model()
            for row in range(model.rowCount()):
                item = model.item(row)
                if item is None:
                    continue
                data = item.data()
                state = Qt.CheckState.Checked if data in allowed else Qt.CheckState.Unchecked
                item.setData(state, Qt.ItemDataRole.CheckStateRole)
            box.refresh_text()

        try:
            self.resetting_filters = True
            _apply(getattr(self, "cmb_source_filter", None), payload.get("flow_types"))
            _apply(getattr(self, "cmb_status_filter", None), payload.get("statuses"))
        except Exception as e:
            print(f"_v2_restore_source_filter warning: {e}")
        finally:
            self.resetting_filters = False

    def _v2_restore_header_filter(self, payload: dict) -> None:
        try:
            # 兼容旧结构 (payload = {mode: {col: spec}}) 与新结构 ({filters, sorts})
            filters_data = payload
            sorts_data = {}
            if isinstance(payload, dict) and ("filters" in payload or "sorts" in payload):
                filters_data = payload.get("filters", {}) or {}
                sorts_data = payload.get("sorts", {}) or {}
            restored_filters = {}
            for mode_key, filters in (filters_data or {}).items():
                if not isinstance(filters, dict):
                    continue
                restored_filters[str(mode_key)] = dict(filters)
            self._v2_header_filters_by_mode = restored_filters
            restored_sorts = {}
            for mode_key, entries in (sorts_data or {}).items():
                if not isinstance(entries, list):
                    continue
                ordered = {}
                for entry in entries:
                    if isinstance(entry, (list, tuple)) and len(entry) == 2:
                        ordered[str(entry[0])] = str(entry[1])
                if ordered:
                    restored_sorts[str(mode_key)] = ordered
            self._v2_header_sorts_by_mode = restored_sorts
            # 同步当前视角的活跃 dict
            if self._v2_view_mode is not None:
                self._v2_load_header_state_for_mode(self._v2_view_mode)
        except Exception as e:
            print(f"_v2_restore_header_filter warning: {e}")

    def _v2_restore_combo_filter(self, payload: dict) -> None:
        cp = getattr(self, "_v2_combo_panel", None)
        if cp is None:
            return
        conds = payload.get("conditions") or []
        if not conds:
            return
        try:
            from lark_pro.views.combo_filter import ComboCondition, LOGIC_ALL, LOGIC_ANY
            from datetime import date as _date
            try:
                cp.blockSignals(True)
                # 移除现有行，但保持至少 1 行以维持 UI 一致
                for r in list(cp._rows):
                    cp.remove_row(r)
                rows = []
                for _ in conds:
                    rows.append(cp.add_row())
                for row_widget, cond_dict in zip(rows, conds):
                    d_from_s = cond_dict.get("date_from", "")
                    d_to_s = cond_dict.get("date_to", "")
                    d_from = _date.fromisoformat(d_from_s) if d_from_s else None
                    d_to = _date.fromisoformat(d_to_s) if d_to_s else None
                    cond = ComboCondition(
                        keys=list(cond_dict.get("keys", []) or []),
                        exclude=bool(cond_dict.get("exclude", False)),
                        all_fields=bool(cond_dict.get("all_fields", False)),
                        terms=list(cond_dict.get("terms", []) or []),
                        date_from=d_from,
                        date_to=d_to,
                    )
                    row_widget.restore(cond)
                logic_pref = str(payload.get("logic", "all"))
                if hasattr(cp, "btn_logic"):
                    cp.btn_logic.setChecked(logic_pref == LOGIC_ANY)
            finally:
                cp.blockSignals(False)
        except Exception as e:
            print(f"_v2_restore_combo_filter warning: {e}")

    def _v2_restore_project_filter(self, payload: dict) -> None:
        pf = getattr(self, "_v2_project_filter", None)
        if pf is None:
            return
        try:
            names = list(payload.get("selected_names") or [])
            if names:
                pf.set_confirmed_names(names, emit=True)
        except Exception as e:
            print(f"_v2_restore_project_filter warning: {e}")

    def _v2_persist_collapsed_groups(self) -> None:
        try:
            if self._lark_pro_cache is None:
                return
            payload = {
                k: sorted(list(v or set()))
                for k, v in (getattr(self, "_v2_collapsed_groups_by_mode", {}) or {}).items()
            }
            self._lark_pro_cache.set_user_pref("collapsed_groups_by_mode", payload)
        except Exception as e:
            print(f"_v2_persist_collapsed_groups warning: {e}")

    # ---- cache / conflict management ---------------------------------------
    def _v2_open_cache_folder(self) -> None:
        cache = getattr(self, "_lark_pro_cache", None)
        if cache is None:
            QMessageBox.information(self, "缓存管理", "缓存服务尚未就绪。")
            return
        path = cache.cache_dir_path()
        if not path or not os.path.isdir(path):
            QMessageBox.warning(self, "缓存管理", f"缓存目录不存在：{path}")
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            QMessageBox.warning(self, "缓存管理", f"打开目录失败：{e}")

    def _v2_snapshot_now(self) -> None:
        cache = getattr(self, "_lark_pro_cache", None)
        if cache is None:
            QMessageBox.information(self, "缓存管理", "缓存服务尚未就绪。")
            return
        try:
            if hasattr(cache, "mark_dirty"):
                cache.mark_dirty()
            cache.snapshot_async()
        except Exception as e:
            QMessageBox.warning(self, "缓存管理", f"启动快照失败：{e}")
            return
        QMessageBox.information(self, "缓存管理", "已在后台开始生成快照，完成后会写入自动缓存目录。")

    def _v2_export_latest_snapshot(self) -> None:
        cache = getattr(self, "_lark_pro_cache", None)
        if cache is None:
            QMessageBox.information(self, "缓存管理", "缓存服务尚未就绪。")
            return
        snaps = cache.list_snapshots()
        if not snaps:
            QMessageBox.information(self, "缓存管理", "暂无可导出的快照，请先点击『立即生成快照』。")
            return
        latest = snaps[-1]
        default_name = os.path.basename(latest.path)
        dest, _ = QFileDialog.getSaveFileName(
            self, "导出快照为…", default_name, "Zip Archive (*.zip)"
        )
        if not dest:
            return
        try:
            cache.export_snapshot(latest.path, dest)
            QMessageBox.information(self, "缓存管理", f"已导出快照到：\n{dest}")
        except Exception as e:
            QMessageBox.warning(self, "缓存管理", f"导出失败：{e}")

    def _v2_show_protected_cells_dialog(self) -> None:
        cache = getattr(self, "_lark_pro_cache", None)
        if cache is None:
            QMessageBox.information(self, "缓存管理", "缓存服务尚未就绪。")
            return
        rows = cache.protected_cells_dump()
        dlg = QDialog(self)
        dlg.setWindowTitle("被保护 / 冲突单元格")
        dlg.resize(900, 520)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            f"以下 {len(rows)} 个单元格被标记为用户已修改，"
            "刷新 Lark&Ramp 数据时不会被覆盖。"
            "你可以选择行并点击下方按钮导出 CSV 留底。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#5f6368;background:#f1f3f4;border-radius:4px;padding:6px;")
        layout.addWidget(hint)
        table = QTableWidget(len(rows), 5, dlg)
        table.setHorizontalHeaderLabels(["record_id", "column", "value", "source", "updated_at"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        for i, r in enumerate(rows):
            for j, key in enumerate(("record_id", "column", "value", "source", "updated_at")):
                item = QTableWidgetItem(str(r.get(key, "") or ""))
                table.setItem(i, j, item)
        table.resizeColumnsToContents()
        layout.addWidget(table, 1)
        btns = QHBoxLayout()
        btn_export = QPushButton("导出为 CSV…", dlg)
        btn_close = QPushButton("关闭", dlg)

        def export_csv():
            if not rows:
                QMessageBox.information(dlg, "导出", "没有可导出的数据。")
                return
            dest, _ = QFileDialog.getSaveFileName(
                dlg, "导出受保护单元格", "protected_cells.csv", "CSV (*.csv)"
            )
            if not dest:
                return
            try:
                import csv as _csv
                with open(dest, "w", encoding="utf-8-sig", newline="") as f:
                    writer = _csv.writer(f)
                    writer.writerow(["record_id", "column", "value", "source", "updated_at"])
                    for r in rows:
                        writer.writerow([
                            r.get("record_id", ""), r.get("column", ""),
                            r.get("value", ""), r.get("source", ""),
                            r.get("updated_at", ""),
                        ])
                QMessageBox.information(dlg, "导出", f"已导出：\n{dest}")
            except Exception as e:
                QMessageBox.warning(dlg, "导出", f"导出失败：{e}")

        btn_export.clicked.connect(export_csv)
        btn_close.clicked.connect(dlg.accept)
        btns.addStretch()
        btns.addWidget(btn_export)
        btns.addWidget(btn_close)
        layout.addLayout(btns)
        dlg.exec()

    # ---- Freeze column controls (Fix 2) -----------------------------------
    def _v2_freeze_at_current(self):
        if self._v2_dyn_grid is None:
            return
        n = self._v2_dyn_grid.freeze_at_current()
        self._v2_remember_frozen_count_for_mode()
        self._v2_persist_frozen_counts()
        self._v2_update_freeze_status(n)

    def _v2_unfreeze(self):
        if self._v2_dyn_grid is None:
            return
        self._v2_dyn_grid.set_frozen_count(0)
        self._v2_remember_frozen_count_for_mode()
        self._v2_persist_frozen_counts()
        self._v2_update_freeze_status(0)

    def _v2_update_freeze_status(self, n: int):
        if not hasattr(self, "_v2_freeze_status") or self._v2_freeze_status is None:
            return
        if n <= 0:
            self._v2_freeze_status.setText("当前未冻结")
            self._v2_freeze_status.setStyleSheet("color: #5f6368;")
        else:
            self._v2_freeze_status.setText(f"已冻结左侧 {n} 列")
            self._v2_freeze_status.setStyleSheet("color: #1a73e8; font-weight: bold;")

    def _v2_apply_frozen_count_for_mode(self) -> None:
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        n = int((getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(key, 0) or 0)
        self._v2_dyn_grid.set_frozen_count(n)
        self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())

    def _v2_remember_frozen_count_for_mode(self) -> None:
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        self._v2_frozen_count_by_mode[key] = int(self._v2_dyn_grid.frozen_count())

    def _v2_persist_frozen_counts(self) -> None:
        try:
            if self._lark_pro_cache is not None:
                self._v2_remember_frozen_count_for_mode()
                self._lark_pro_cache.set_user_pref(
                    "frozen_columns_by_mode",
                    {k: int(v or 0) for k, v in (self._v2_frozen_count_by_mode or {}).items()},
                )
        except Exception as e:
            print(f"_v2_persist_frozen_counts warning: {e}")

    def _v2_remember_header_state_for_mode(self) -> None:
        if self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        self._v2_header_filters_by_mode[key] = dict(getattr(self, "_v2_grid_header_filters", {}) or {})
        self._v2_header_sorts_by_mode[key] = dict(getattr(self, "_v2_grid_header_sorts", {}) or {})

    def _v2_load_header_state_for_mode(self, mode) -> None:
        key = getattr(mode, "value", str(mode))
        self._v2_grid_header_filters = dict((getattr(self, "_v2_header_filters_by_mode", {}) or {}).get(key, {}) or {})
        self._v2_grid_header_sorts = dict((getattr(self, "_v2_header_sorts_by_mode", {}) or {}).get(key, {}) or {})

    def _build_v2_home_view_bar(self):
        """Homepage-only view switcher; the rest of TopToolbar stays in Start."""
        bar = QFrame(self)
        bar.setObjectName("home_view_bar")
        bar.setStyleSheet(
            "#home_view_bar { background:#F6F8FA; border:1px solid #D0D7DE; border-radius:6px; }"
            "#home_view_bar QToolButton { padding:4px 14px; border-radius:4px; font-weight:bold; }"
            "#home_view_bar QToolButton:hover { background:#E9EEF6; }"
            "#home_view_bar QToolButton:checked { background:#DFF0E6; color:#107C41; border:1px solid #107C41; }"
        )
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)
        layout.addWidget(QLabel("常用视角："))
        self._v2_home_view_buttons = {}
        for mode_value, label, action_id in (
            ("cost_summary", "成本汇总", "view.cost_summary"),
            ("flow", "流程视角", "view.flow"),
            ("contract", "合约视角", "view.contract"),
            ("cost_code", "科目视角", "view.cost_code"),
            ("supplier", "供应商视角", "view.supplier"),
            ("metrics", "指标分析", "view.metrics"),
            ("fee_category", "费用类别视角", "view.fee_category"),
        ):
            btn = QToolButton(bar)
            btn.setText(label)
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.clicked.connect(lambda _checked=False, aid=action_id: self._v2_on_toolbar_action(aid, {}))
            layout.addWidget(btn)
            self._v2_home_view_buttons[mode_value] = btn
        layout.addStretch()
        return bar

    def _v2_create_summary_filter_button(self, parent=None):
        btn = QToolButton(parent or self)
        btn.setText("成本汇总筛选 ▾")
        btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(btn)
        for value in ("Speed Lark", "Ramp", "Payment - Project Expense (Hard Cost)"):
            act = QAction(value, menu)
            act.setCheckable(True)
            act.setChecked(value in self._v2_summary_flow_types)
            act.triggered.connect(lambda checked, v=value: self._v2_toggle_summary_filter("flow", v, checked))
            menu.addAction(act)
        menu.addSeparator()
        for value in ("Approved", "Under Review", "Ramp"):
            act = QAction(value, menu)
            act.setCheckable(True)
            act.setChecked(value in self._v2_summary_statuses)
            act.triggered.connect(lambda checked, v=value: self._v2_toggle_summary_filter("status", v, checked))
            menu.addAction(act)
        btn.setMenu(menu)
        return btn

    def _v2_toggle_summary_filter(self, kind: str, value: str, checked: bool) -> None:
        target = self._v2_summary_flow_types if kind == "flow" else self._v2_summary_statuses
        if checked:
            target.add(value)
        else:
            target.discard(value)
        self._v2_cost_summary_cache = None
        self._v2_refresh_grid()

    def _v2_set_home_view_mode(self, mode_value: str) -> None:
        for key, btn in (getattr(self, "_v2_home_view_buttons", {}) or {}).items():
            btn.blockSignals(True)
            btn.setChecked(key == mode_value)
            btn.blockSignals(False)
        if getattr(self, "_v2_summary_filter_btn", None) is not None:
            self._v2_summary_filter_btn.setVisible(mode_value == "cost_summary")
        if getattr(self, "_v2_summary_project_btn", None) is not None:
            self._v2_summary_project_btn.setVisible(mode_value == "cost_summary")

    def _v2_summary_record_allowed(self, rec) -> bool:
        flow_type = str(getattr(rec, "display_flow_type", "") or rec.get("flow_type") or "").strip()
        status = str(getattr(rec, "status_text", "") or rec.get("status") or "").strip()
        return (
            flow_type in (self._v2_summary_flow_types or set())
            and status in (self._v2_summary_statuses or set())
        )

    def _v2_default_summary_projects(self) -> list:
        raw = """
899 N 19th St
3244 Riddle Rd
931 McKendrie St( TWO ADUS)
374 S 21st St || ADU
850 Villa Ave
634 Elmbrook Way
1620 Lucretia Ct
88 Melrose Ave
4328 Bayne Pl
1073 Crosswind Ct
528 Downing Ave
771 N 16th St
432 N 7th St
125 Kirk Ave
1417 Meadow Glen Way
940 N 7th St
2 Lowery Dr, Atherton
10690 & 10692 Santa Lucia Rd
15549 Miller Ave
4271 Ogden Dr
234 Kirk Ave
1990 Creek Dr
560 Madrone, Sunnyvale
1682 Jamestown Dr
99 Llewellyn Ave
2496 Glen Angus Way
2432 Quimby Rd
14781 McVay Ave
16970 Cypress Way, Los Gatos
2316 Loma Prieta Ln, Menlo Park
1345 Olympia, Campbell
214 Sequoia Ave, Redwood City
280 Yerba Buena Pl, Los Altos
645 Jackson St, Santa Clara
1049 Woodland Ave, Menlo Park
4179 Moreland Way, San Jose
1343 Poplar Ave, Sunnyvale
669 17th Ave
1151 Hazel Ave
2311 Warner Range Ave
10341 Haga Way
20 Castle Ct
1374 Hampton Dr
4041 Marianne Dr
1589 Keesling Ave
975 Berry Ave
298 W Duane Ave
22645 San Juan Rd
215 O'Keefe St
1585 Holt Ave
699 S 9th St
1213 Almaden Ave
410 Mayellen Ave
970-972 S 8th St
83 N King Rd
1065 Tenth Ave
1933 Everglade Ave
1221 Michigan Ave
10620 Culbertson Dr
10812 Hubbard Way
10582 Santa Lucia Rd
812 S 8th St
102 E Maude Ave
1266 Candia Dr
785 Lewiston Ct
3781 Nathan Way
2724 Glen Ferguson Cir
1257 Bracebridge Ct
1424 Grant Rd
222 Southside Dr
10566 John Way
15035 Stratford Dr
1183 Shoreland Dr
6932 Serenity Way
33305 Sandpiper Pl
444 Pocatello Dr
733 Old Orchard Rd
1059 Ernst Way
3228 Camby Rd
755 E Monterey Ave
1258 Doral Ct
2161 W Cerritos Avenue
6418 Elmhurst Ave
11891 Berlyn Dove Ct
916 W Doublegrove St
1232 Fieldgate Ave
3 Blue River
8120 & 8126 White Oak Ave
"""
        return [line.strip() for line in raw.splitlines() if line.strip()]

    def _v2_load_summary_project_filter(self) -> set:
        if self._v2_summary_project_filter is not None:
            return set(self._v2_summary_project_filter)
        values = self._v2_default_summary_projects()
        try:
            import json as _json
            from lark_pro.db import SettingsDAO
            if self._lark_pro_db is not None:
                raw = SettingsDAO(self._lark_pro_db).get("cost_summary_project_filter")
                if raw:
                    data = _json.loads(raw)
                    if isinstance(data, list):
                        values = [str(v).strip() for v in data if str(v).strip()]
        except Exception as e:
            print(f"_v2_load_summary_project_filter warning: {e}")
        self._v2_summary_project_filter = set(values)
        return set(values)

    def _v2_save_summary_project_filter(self) -> None:
        try:
            import json as _json
            from lark_pro.db import SettingsDAO
            if self._lark_pro_db is not None:
                SettingsDAO(self._lark_pro_db).set(
                    "cost_summary_project_filter",
                    _json.dumps(sorted(self._v2_load_summary_project_filter(), key=str.casefold), ensure_ascii=False),
                )
        except Exception as e:
            print(f"_v2_save_summary_project_filter warning: {e}")

    def _v2_rebuild_summary_project_menu(self) -> None:
        btn = getattr(self, "_v2_summary_project_btn", None)
        if btn is None:
            return
        selected = self._v2_load_summary_project_filter()
        menu = QMenu(btn)
        menu.addAction("全选默认项目", lambda: self._v2_set_all_summary_projects(True))
        menu.addAction("清空项目筛选", lambda: self._v2_set_all_summary_projects(False))
        menu.addSeparator()
        for value in self._v2_default_summary_projects():
            act = QAction(value, menu)
            act.setCheckable(True)
            act.setChecked(value in selected)
            act.triggered.connect(lambda checked, v=value: self._v2_toggle_summary_project(v, checked))
            menu.addAction(act)
        btn.setMenu(menu)

    def _v2_set_all_summary_projects(self, checked: bool) -> None:
        self._v2_summary_project_filter = set(self._v2_default_summary_projects()) if checked else set()
        self._v2_save_summary_project_filter()
        self._v2_rebuild_summary_project_menu()
        self._v2_cost_summary_cache = None
        self._v2_refresh_grid()

    def _v2_toggle_summary_project(self, value: str, checked: bool) -> None:
        selected = self._v2_load_summary_project_filter()
        if checked:
            selected.add(value)
        else:
            selected.discard(value)
        self._v2_summary_project_filter = selected
        self._v2_save_summary_project_filter()
        self._v2_cost_summary_cache = None
        self._v2_refresh_grid()

    def _v2_project_filter_key(self, text: str) -> set:
        try:
            from lark_pro.project_map import address_prefix_core, normalize_address_core
            return {v for v in {
                str(text or "").strip().casefold(),
                normalize_address_core(text).casefold(),
                address_prefix_core(text).casefold(),
            } if v}
        except Exception:
            return {str(text or "").strip().casefold()} if str(text or "").strip() else set()

    def _v2_filter_cost_summary_rows(self, rows):
        """成本汇总视角的项目筛选门槛 (修复: 优先尊重侧栏 ProjectFilterWidget)。

        - 若 ProjectFilterWidget 已确认且有选中项目, 直接以它的 selected_names
          作为白名单 (用户最新需求: 数据源筛选确认后应立即体现在数据展示)。
        - 否则 fallback 到 toolbar 上独立的「成本汇总项目下拉」白名单。
        - 若两者都为空, 不展示任何 summary 行 (与原行为保持一致)。
        """
        proj_filter_names: set = set()
        if self._v2_project_filter is not None:
            try:
                state = self._v2_project_filter.state()
                if not state.is_empty():
                    proj_filter_names = {
                        str(n or "").strip()
                        for n in (getattr(state, "selected_names", set()) or set())
                        if str(n or "").strip()
                    }
            except Exception:
                proj_filter_names = set()
        if proj_filter_names:
            selected = proj_filter_names
        else:
            selected = self._v2_load_summary_project_filter()
        if not selected:
            return []
        selected_keys = set()
        for item in selected:
            selected_keys.update(self._v2_project_filter_key(item))
        out = []
        for row in rows:
            values = [row.cells.get("summary_project_name", ""), row.cells.get("summary_mapped_projects", "")]
            values.extend(row.raw_cells.get("filter_names") or [])
            row_keys = set()
            for value in values:
                row_keys.update(self._v2_project_filter_key(str(value or "")))
            if row_keys & selected_keys:
                out.append(row)
        return out

    # ---- TopToolbar action dispatcher (Batch B1) --------------------------
    def _v2_on_toolbar_action(self, action_id: str, payload: dict):
        """Single fan-out for every TopToolbar emit. Keeps the main window
        free of one-off slots."""
        try:
            from lark_pro.views.grid_columns import ViewMode
        except Exception:
            ViewMode = None  # noqa: N806

        # --- 自动更新数据库 ---
        if action_id == "auto_update.speed_lark":
            self.start_lark_data_refresh(sources={SOURCE_SPEED_LARK})
            return
        if action_id == "auto_update.ramp":
            self.start_lark_data_refresh(sources={SOURCE_RAMP})
            return
        if action_id == "auto_update.payment_lark":
            self.start_lark_data_refresh(sources={SOURCE_PAYMENT_LARK})
            return
        if action_id == "auto_update.project":
            QMessageBox.information(self, "Project 更新",
                                    "Project 表的自动更新将在后续版本接入，敬请期待。")
            return

        # --- 手动导入数据库 ---
        if action_id.startswith("manual_import."):
            if action_id == "manual_import.format_help":
                try:
                    from lark_pro.views.import_help_dialog import ImportHelpDialog
                    ImportHelpDialog(self).exec()
                except Exception as e:
                    print(f"ImportHelpDialog failed: {e}")
                    # Fall back to the legacy summary if the new dialog fails.
                    self.show_excel_requirements()
            elif action_id == "manual_import.budget":
                self._v2_import_budget_file()
            elif action_id == "manual_import.dynamic_cost":
                self._v2_import_external_cost_file()
            elif action_id == "manual_import.feishu_dynamic_cost":
                self._v2_import_external_cost_feishu()
            elif action_id == "manual_import.scope":
                self._v2_import_scope_file()
            else:
                self.select_excel_file()
            return

        # --- 导出数据库 ---
        if action_id.startswith("export."):
            mode = "excel" if action_id.endswith(".xlsx") else "csv"
            self.export_data(mode)
            return

        # --- 保存及同步 ---
        if action_id == "save.local":
            self._v2_save_local()
            return
        if action_id == "sync.upload":
            self._cloud_sync_action(direction="upload")
            return
        if action_id == "sync.pull":
            self._cloud_sync_action(direction="pull")
            return

        # --- 视角切换 ---
        if action_id == "view.cost_summary" and ViewMode is not None:
            self._v2_project_drilldown_key = ""
            self._v2_summary_drilldown_active = False
            self._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
            return
        if action_id == "view.cost_code" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.COST_CODE)
            return
        if action_id == "view.contract" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.CONTRACT)
            return
        if action_id == "view.flow" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.FLOW)
            return
        if action_id == "view.supplier" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.SUPPLIER)
            return
        if action_id == "view.metrics" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.METRICS)
            return
        if action_id == "view.fee_category" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.FEE_CATEGORY)
            return

        # --- 撤销 / 重做 ---
        if action_id == "edit.undo":
            if self._v2_undo_stack is not None:
                self._v2_undo_stack.undo()
            return
        if action_id == "edit.redo":
            if self._v2_undo_stack is not None:
                self._v2_undo_stack.redo()
            return

        # --- 列显示 / 隐藏 ---
        if action_id == "columns.toggle":
            self._v2_open_column_dialog()
            return

        # --- 隐藏被拆分行 ---
        if action_id == "splits.hide":
            self._v2_hide_split_rows = True
            if self._v2_top_toolbar is not None and hasattr(self._v2_top_toolbar, "set_split_rows_hidden"):
                self._v2_top_toolbar.set_split_rows_hidden(True)
            self._v2_refresh_grid()
            return
        if action_id == "splits.show":
            self._v2_hide_split_rows = False
            if self._v2_top_toolbar is not None and hasattr(self._v2_top_toolbar, "set_split_rows_hidden"):
                self._v2_top_toolbar.set_split_rows_hidden(False)
            self._v2_refresh_grid()
            return
        if action_id == "splits.open_parents":
            self._v2_open_current_project_split_parents()
            return

        # --- AI / 翻译 ---
        if action_id == "ai.analyze_filtered":
            self._v2_prepare_ai_analysis()
            return
        if action_id == "ai.settings":
            self._open_ai_settings()
            return
        if action_id == "translate.cell":
            self._v2_translate_selected_cells()
            return

        # --- 在线表格 (Phase 20) ---
        try:
            from lark_pro.services.embed_browser import ONLINE_LINKS
        except Exception:
            ONLINE_LINKS = {}
        if action_id in ONLINE_LINKS:
            try:
                webbrowser.open(ONLINE_LINKS[action_id][1])
            except Exception as e:
                QMessageBox.warning(self, "在线表格", f"无法打开链接：{e}")
            return

        print(f"unknown toolbar action: {action_id} payload={payload}")

    def _open_ai_settings(self, preferred_provider=None, preferred_model=None):
        try:
            from lark_pro.views.ai_settings_dialog import AISettingsDialog
            settings = None
            try:
                from lark_pro.db import SettingsDAO
                if self._lark_pro_db is not None:
                    settings = SettingsDAO(self._lark_pro_db)
            except Exception:
                settings = None
            dlg = AISettingsDialog(self, settings_dao=settings)
            if preferred_provider and hasattr(dlg, "set_provider_model"):
                dlg.set_provider_model(preferred_provider, preferred_model or "")
            if dlg.exec() == QDialog.DialogCode.Accepted:
                sel = dlg.selection()
                try:
                    if settings is not None:
                        for key in (
                            "provider",
                            "model",
                            "base_url",
                            "preset",
                            "tasks",
                            "include_attachments",
                            "batch_enabled",
                            "batch_mode",
                            "max_rows",
                        ):
                            settings.set(f"ai.{key}", str(sel.get(key, "")))
                except Exception as e:
                    print(f"AI settings persist warning: {e}")
                return True
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.warning(self, "AI 设置", f"无法打开 AI 设置：\n{e}")
        return False

    def _v2_prepare_ai_analysis(self, row_id=None):
        """Start AI analysis for a single row or the current filtered set."""
        if self._v2_ai_worker is not None and self._v2_ai_worker.isRunning():
            QMessageBox.information(self, "AI 分析", "已有 AI 分析任务正在运行，请等待完成或取消。")
            return

        config = self._v2_read_ai_config()
        provider = config["provider"]
        model = config["model"]
        include_attachments = config["include_attachments"]
        batch_enabled = config["batch_enabled"]
        batch_mode = config["batch_mode"]
        max_rows = config["max_rows"]
        tasks = config["tasks"]
        task_labels = config["task_labels"]
        has_key = config["has_key"]

        if not has_key:
            reply = QMessageBox.question(
                self,
                "AI 分析",
                "尚未配置当前 AI 服务商的 API Key。\n\n是否现在打开 AI 设置？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._v2_on_toolbar_action("ai.settings", {})
            return

        if row_id is not None:
            rec_id = self._v2_row_id_to_record_id(row_id)
            rec = self._record_by_id(rec_id)
            records = [rec] if rec is not None else []
            scope_text = f"单行分析：{row_id}"
        else:
            visible_ids = getattr(self, "_v2_filtered_ids", None)
            if visible_ids is not None:
                ids = sorted(int(x) for x in visible_ids)
                records = [self._record_by_id(i) for i in ids]
            else:
                records = list(getattr(self, "_lark_pro_records", []) or [])
            records = [r for r in records if r is not None]
            scope_text = f"当前筛选结果：{len(records)} 行"

        row_count = len(records)
        if row_count <= 0:
            QMessageBox.information(self, "AI 分析", "没有可分析的记录。")
            return
        if not tasks:
            QMessageBox.information(self, "AI 分析", "请先在 AI 设置中至少选择一个分析事项。")
            return

        mode_text = "Batch 模式" if batch_enabled and row_count > 1 else "即时模式"
        if batch_enabled and row_count > 1:
            mode_text += f"（{batch_mode}）"
        if row_count > max_rows:
            reply = QMessageBox.question(
                self,
                "AI 批量分析",
                f"当前选择 {row_count} 行，超过单次批量上限 {max_rows} 行。\n\n"
                f"是否只分析前 {max_rows} 行？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            records = records[:max_rows]
            row_count = len(records)

        reply = QMessageBox.question(
            self,
            "开始 AI 分析",
            f"{scope_text}\n"
            f"服务商：{provider}\n"
            f"模型：{model or '默认模型'}\n"
            f"执行方式：{mode_text}\n"
            f"读取附件摘要：{'是' if include_attachments else '否'}\n"
            f"分析事项：{', '.join(task_labels) if task_labels else '未选择'}\n\n"
            f"将提交 {row_count} 行给 AI，是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        payloads = [self._v2_ai_payload_for_record(rec) for rec in records]
        self._v2_start_ai_worker(config, payloads)

    def _v2_read_ai_config(self):
        settings = None
        try:
            from lark_pro.db import SettingsDAO
            if self._lark_pro_db is not None:
                settings = SettingsDAO(self._lark_pro_db)
        except Exception:
            settings = None

        def get_setting(key, default=""):
            if settings is None:
                return default
            try:
                return str(settings.get(key, default) or default)
            except Exception:
                return default

        provider = get_setting("ai.provider", "openai") or "openai"
        model = get_setting("ai.model", "")
        preset = get_setting("ai.preset", "quick_check") or "quick_check"
        tasks_raw = get_setting("ai.tasks", "")
        include_attachments = get_setting("ai.include_attachments", "0") == "1"
        batch_enabled = get_setting("ai.batch_enabled", "0") == "1"
        batch_mode = get_setting("ai.batch_mode", "auto") or "auto"
        base_url = get_setting("ai.base_url", "")
        try:
            max_rows = int(get_setting("ai.max_rows", "200") or "200")
        except ValueError:
            max_rows = 200
        try:
            from lark_pro.services.ai import AI_PRESETS, AI_TASKS, load_api_key
            if tasks_raw:
                tasks = [x.strip() for x in tasks_raw.split(",") if x.strip()]
            else:
                meta = AI_PRESETS.get(preset) or AI_PRESETS.get("quick_check") or {}
                tasks = list(meta.get("tasks") or [])
                include_attachments = bool(meta.get("include_attachments", include_attachments))
            task_labels = [AI_TASKS.get(t, t) for t in tasks]
            has_key = bool(load_api_key(provider))
        except Exception:
            tasks = [x.strip() for x in tasks_raw.split(",") if x.strip()]
            task_labels = tasks
            has_key = False
        return {
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "preset": preset,
            "tasks": tasks,
            "task_labels": task_labels,
            "include_attachments": include_attachments,
            "batch_enabled": batch_enabled,
            "batch_mode": batch_mode,
            "max_rows": max_rows,
            "has_key": has_key,
        }

    def _v2_ai_payload_for_record(self, rec):
        return {
            "row_id": str(rec.record_id),
            "record_key": getattr(rec, "record_key", ""),
            "flow_type": rec.get("flow_type"),
            "request_no": rec.get("request_no"),
            "status": rec.get("status"),
            "desc_project": rec.get("desc_project"),
            "has_attachment": rec.get("has_attachment"),
            "attachment_count": rec.get("attachment_count"),
            "url": rec.get("url"),
            "desc_reason": rec.get("desc_reason"),
            "desc_details": rec.get("desc_details"),
            "desc_cost_code": rec.get("desc_cost_code"),
            "sw_cost_code": rec.get("sw_cost_code"),
            "payer": rec.get("payer"),
            "payee": rec.get("payee"),
            "amount": rec.get("amount"),
            "flow_split_amount": rec.get("flow_split_amount"),
            "sw_split_amount": rec.get("sw_split_amount"),
            "desc_project_addr": rec.get("desc_project_addr"),
            "sw_project_addr": rec.get("sw_project_addr"),
            "remark": rec.get("remark"),
        }

    def _v2_ai_cost_code_reference(self, limit=160):
        idx = getattr(self, "_lark_pro_cost_codes", None)
        entries = list(getattr(idx, "ordered", []) or [])[:limit]
        lines = []
        for e in entries:
            text = " | ".join(x for x in [e.code, e.description, e.desc_zh, e.scope_zh or e.scope_en] if x)
            if text:
                lines.append(text)
        return "\n".join(lines)

    def _v2_ai_project_reference(self, limit=160):
        idx = getattr(self, "_lark_pro_projects", None)
        try:
            projects = list(idx.parent_projects())[:limit] if idx is not None else []
        except Exception:
            projects = []
        return "\n".join(p.display for p in projects if getattr(p, "display", ""))

    def _v2_start_ai_worker(self, config, payloads):
        provider_config = {
            "provider": config.get("provider", "openai"),
            "model": config.get("model", ""),
            "base_url": config.get("base_url", ""),
        }
        options_config = {
            "tasks": config.get("tasks", []),
            "preset": config.get("preset", "quick_check"),
            "batch_enabled": config.get("batch_enabled", False),
            "batch_mode": config.get("batch_mode", "auto"),
            "include_attachments": config.get("include_attachments", False),
            "max_rows": config.get("max_rows", 200),
        }
        worker = AIAnalyzeWorker(
            provider_config,
            payloads,
            options_config,
            cost_code_reference=self._v2_ai_cost_code_reference(),
            project_reference=self._v2_ai_project_reference(),
            parent=self,
        )
        self._v2_ai_worker = worker
        dlg = QProgressDialog("正在 AI 分析…", "取消", 0, len(payloads), self)
        dlg.setWindowTitle("AI 分析")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.canceled.connect(worker.request_abort)
        self._v2_ai_progress_dialog = dlg
        worker.progress.connect(self._v2_on_ai_progress)
        worker.finished_ok.connect(self._v2_on_ai_finished)
        worker.failed.connect(self._v2_on_ai_failed)
        worker.finished.connect(lambda: setattr(self, "_v2_ai_worker", None))
        worker.start()
        dlg.show()

    def _v2_on_ai_progress(self, done, total, message):
        dlg = getattr(self, "_v2_ai_progress_dialog", None)
        if dlg is not None:
            dlg.setMaximum(max(1, int(total or 1)))
            dlg.setValue(int(done or 0))
            dlg.setLabelText(message)

    def _v2_on_ai_finished(self, results):
        dlg = getattr(self, "_v2_ai_progress_dialog", None)
        if dlg is not None:
            dlg.close()
            self._v2_ai_progress_dialog = None
        self._v2_ai_last_results = list(results or [])
        self._v2_show_ai_results(self._v2_ai_last_results)

    def _v2_on_ai_failed(self, error):
        dlg = getattr(self, "_v2_ai_progress_dialog", None)
        if dlg is not None:
            dlg.close()
            self._v2_ai_progress_dialog = None
        QMessageBox.warning(self, "AI 分析", str(error))

    def _v2_show_ai_results(self, results):
        ok = [r for r in results if r.get("ok")]
        failed = [r for r in results if not r.get("ok")]
        suggestions = []
        for r in ok:
            suggestions.extend(r.get("suggestions") or [])
        lines = [
            f"完成 {len(ok)} 行，失败 {len(failed)} 行。",
            f"收到 {len(suggestions)} 条可审阅修改建议。",
        ]
        for r in ok[:5]:
            analysis = clean_text(r.get("analysis", ""))
            if analysis:
                lines.append(f"\n行 {r.get('row_id')}: {analysis[:350]}")
            row_suggestions = r.get("suggestions") or []
            for s in row_suggestions[:3]:
                lines.append(f"  建议 {s.column}: {s.old_value} -> {s.new_value}（{s.reasoning[:120]}）")
        if failed:
            preview = "; ".join(f"行 {r.get('row_id')}: {r.get('error')}" for r in failed[:3])
            lines.append("\n失败示例：" + preview)
        if suggestions:
            lines.append("\n是否一键应用所有 AI 修改建议？应用后仍会走现有单元格写入、拆分刷新和审计日志。")
            reply = QMessageBox.question(
                self,
                "AI 分析结果",
                "\n".join(lines),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                applied, skipped = self._v2_apply_ai_suggestions(suggestions)
                QMessageBox.information(
                    self,
                    "AI 建议应用完成",
                    f"已应用 {applied} 条建议，跳过 {skipped} 条。",
                )
            return
        lines.append("\n当前没有可一键应用的修改建议；分析结果已保存在本次会话内。")
        QMessageBox.information(self, "AI 分析结果", "\n".join(lines))

    def _v2_apply_ai_suggestions(self, suggestions):
        allowed = {"sw_cost_code", "sw_project_addr", "sw_split_amount", "payee", "remark"}
        applied = 0
        skipped = 0
        for s in suggestions or []:
            try:
                col = str(getattr(s, "column", "") or "")
                new_value = str(getattr(s, "new_value", "") or "")
                if col not in allowed or not new_value:
                    skipped += 1
                    continue
                rec_id = int(str(getattr(s, "row_id", "") or "-1"))
                rec = self._record_by_id(rec_id)
                if rec is None:
                    skipped += 1
                    continue
                old_value = rec.get(col)
                if str(old_value or "") == new_value:
                    skipped += 1
                    continue
                if self._v2_undo_stack is not None:
                    self._v2_undo_stack.push(CellEditCommand(
                        self, rec_id, col, old_value, new_value, row_id=str(rec_id)
                    ))
                else:
                    self._v2_write_cell(rec_id, col, new_value, row_id=str(rec_id), old_value=old_value)
                applied += 1
            except Exception as e:
                print(f"_v2_apply_ai_suggestions warning: {e}")
                skipped += 1
        return applied, skipped

    def _v2_open_column_dialog(self):
        """Open the column-show/hide dialog (Batch B4)."""
        if not USE_NEW_GRID or self._v2_dyn_grid is None:
            return
        try:
            from lark_pro.views.column_dialog import ColumnVisibilityDialog
            from lark_pro.views.grid_columns import COLUMNS, GROUP_BY_ID, visible_columns
            visible = visible_columns(self._v2_view_mode)
            dlg = ColumnVisibilityDialog(visible, GROUP_BY_ID,
                                         hidden_keys=set(self._v2_hidden_keys), parent=self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self._v2_hidden_keys = set(dlg.hidden_keys())
                self._v2_refresh_grid()
                self._v2_persist_hidden_keys()
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"_v2_open_column_dialog error: {e}")

    def _v2_default_hidden_keys_for_mode(self, mode) -> set:
        try:
            from lark_pro.views.grid_columns import ViewMode
            if mode == ViewMode.COST_CODE:
                return {
                    "adjustment_log",
                    "contract_planned_no",
                    "contract_planned_name",
                    "contract_planned",
                    "incurred_dynamic_cost",
                    "contract_name",
                    "contract_total",
                    "contract_amount",
                    "contract_split_subject",
                    "contract_split_amount",
                    "contract_kind",
                    "contract_standalone",
                }
            if mode == ViewMode.CONTRACT:
                return {"adjustment_log", "contract_total"}
            if mode == ViewMode.METRICS:
                if getattr(self, "_v2_metric_mode", "unit_price") == "area":
                    return {"adjustment_log", "metric_qty", "metric_unit", "budget_unit_metric", "dynamic_unit_metric"}
                return {"adjustment_log", "metric_area_type", "metric_area", "budget_area_metric", "dynamic_area_metric"}
            return {"adjustment_log"}
        except Exception:
            return {"adjustment_log"}

    def _v2_hidden_keys_for_mode(self, mode) -> set:
        key = getattr(mode, "value", str(mode))
        store = getattr(self, "_v2_hidden_keys_by_mode", {}) or {}
        if key in store:
            hidden = set(store.get(key) or [])
            try:
                from lark_pro.views.grid_columns import ViewMode
                if mode == ViewMode.METRICS:
                    hidden.difference_update({
                        "metric_qty", "metric_unit", "budget_unit_metric", "dynamic_unit_metric",
                        "metric_area_type", "metric_area", "budget_area_metric", "dynamic_area_metric",
                    })
                    hidden.update(self._v2_default_hidden_keys_for_mode(mode))
                elif mode == ViewMode.COST_CODE:
                    hidden.update(self._v2_default_hidden_keys_for_mode(mode))
            except Exception:
                pass
            return hidden
        return self._v2_default_hidden_keys_for_mode(mode)

    def _v2_remember_hidden_keys_for_mode(self) -> None:
        if self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        self._v2_hidden_keys_by_mode[key] = set(self._v2_hidden_keys or set())

    def _v2_persist_hidden_keys(self):
        """Persist v2 hidden-column set to the lark_pro cache JSON."""
        try:
            if self._lark_pro_cache is not None:
                self._v2_remember_hidden_keys_for_mode()
                payload = {
                    key: sorted(values)
                    for key, values in (self._v2_hidden_keys_by_mode or {}).items()
                }
                self._lark_pro_cache.set_user_pref("hidden_columns_by_mode", payload)
        except Exception as e:
            print(f"persist hidden_columns failed: {e}")

    # ------------------------------------------------------------------
    # Phase 8.5 — v2 grid selection statistics
    # ------------------------------------------------------------------

    _AMOUNT_COLUMN_KEYS = (
        "amount", "flow_amount", "split_amount", "sw_split_amount",
        "contract_total", "contract_amount", "paid_total", "remain_amount",
        "bg_amount", "bg_price", "metric_budget_amount", "metric_dynamic_cost",
        "fee_budget_amount", "fee_contract_amount", "fee_incurred_dynamic_cost",
        "fee_unincurred_dynamic_cost", "fee_dynamic_cost",
    )

    def _v2_translate_selected_cells(self) -> None:
        """Translate selected v2 grid cells in one provider call."""
        if self._v2_dyn_grid is None:
            return
        try:
            model = self._v2_dyn_grid.grid_model()
            cols = model.columns()
            indexes = []
            sm = self._v2_dyn_grid.selectionModel()
            if sm is not None:
                indexes = sm.selectedIndexes()
            if not indexes:
                ix = self._v2_dyn_grid.currentIndex()
                indexes = [ix] if ix.isValid() else []
            indexes = sorted(
                (ix for ix in indexes if ix.isValid()),
                key=lambda ix: (ix.row(), ix.column()),
            )
            items = []
            for ix in indexes:
                label = cols[ix.column()].label if 0 <= ix.column() < len(cols) else f"列{ix.column() + 1}"
                text = clean_text(model.data(ix, Qt.ItemDataRole.DisplayRole))
                if text:
                    items.append((ix.row() + 1, label, text))
            self.translate_cell_texts(items)
        except Exception as e:
            QMessageBox.warning(self, "翻译失败", f"读取选区失败：\n{e}")

    def _v2_update_selection_stats(self) -> None:
        """Recompute and display selection-amount statistics for the v2 grid.

        Pulls values from the currently selected cells in the dynamic Grid.
        Only the columns in ``_AMOUNT_COLUMN_KEYS`` are summed — selections
        in text columns are ignored. The bottom-right ``lbl_selection_stats``
        label is updated in-place.
        """
        if (
            not USE_NEW_GRID
            or self._v2_dyn_grid is None
            or not hasattr(self, "lbl_selection_stats")
        ):
            return
        try:
            sm = self._v2_dyn_grid.selectionModel()
            if sm is None:
                return
            model = self._v2_dyn_grid.grid_model()
            cols = model.columns()
            indexes = sm.selectedIndexes()
            values: list = []
            for ix in indexes:
                if not ix.isValid():
                    continue
                col = cols[ix.column()] if 0 <= ix.column() < len(cols) else None
                if col is None or col.key not in self._AMOUNT_COLUMN_KEYS:
                    continue
                raw = model.data(ix, Qt.ItemDataRole.DisplayRole) or ""
                text = str(raw).replace(",", "").replace("$", "").strip()
                if not text or text in {"-", "—"}:
                    continue
                try:
                    values.append(float(text))
                except ValueError:
                    continue
            count = len(values)
            if count == 0:
                self.lbl_selection_stats.setText(
                    "选区：金额数量 0 合计 0.00 平均 0.00 最小 0.00 最大 0.00"
                )
                return
            total = sum(values)
            avg = total / count
            mn = min(values)
            mx = max(values)
            self.lbl_selection_stats.setText(
                f"选区：金额数量 {count} 合计 {total:,.2f} 平均 {avg:,.2f} "
                f"最小 {mn:,.2f} 最大 {mx:,.2f}"
            )
        except Exception as e:
            # Never let stats updates crash the grid signal flow.
            print(f"_v2_update_selection_stats warning: {e}")

    # ------------------------------------------------------------------
    # Phase 7.2 — default combo conditions
    # ------------------------------------------------------------------

    def _apply_default_combo_conditions(self) -> None:
        """Seed the v2 ComboFilterPanel with the user's preferred defaults.

        Per the spec (item 1.⑦ + Phase 7.2):
            * 流程类型 should default to Speed Lark / Ramp / Payment Hard Cost
            * 流程状态 should default to Approved / Under Review / Ramp

        The implementation uses an "include keywords" condition because the
        existing ``ComboFilterPanel`` data model supports exactly that.
        """
        panel = self._v2_combo_panel
        if panel is None:
            return
        try:
            from lark_pro.views.combo_filter import ComboCondition
            from lark_pro.schema import DEFAULT_FLOW_TYPE_FILTER, DEFAULT_STATUS_FILTER
            defaults = [
                ComboCondition(
                    keys=["flow_type"],
                    exclude=False, all_fields=False,
                    terms=list(DEFAULT_FLOW_TYPE_FILTER),
                ),
                ComboCondition(
                    keys=["flow_status"],
                    exclude=False, all_fields=False,
                    terms=list(DEFAULT_STATUS_FILTER),
                ),
            ]
            panel.apply_default_conditions(defaults)
        except Exception as e:
            print(f"_apply_default_combo_conditions warning: {e}")

    # ------------------------------------------------------------------
    # Phase 9.2 — Scope/Budget toolbar (warm-color row above the v2 grid)
    # ------------------------------------------------------------------

    def _scope_bar_action(self, action_id: str) -> None:
        """Open the Excel file backing the clicked scope-bar button."""
        import subprocess
        # 项目 7 — 在线表格菜单从顶栏迁到此处后，由本方法统一调度。
        if action_id.startswith("online.") or action_id in {
            "scope.budget_alhomes", "scope.budget_alera", "scope.dynamic_cost",
        }:
            try:
                from lark_pro.services.embed_browser import ONLINE_LINKS
            except Exception:
                ONLINE_LINKS = {}
            item = ONLINE_LINKS.get(action_id)
            url = item[1] if item else ""
            if not url:
                return
            try:
                webbrowser.open(url)
            except Exception as e:
                QMessageBox.warning(self, "在线表格", f"无法打开链接：{e}")
            return
        targets = {
            "scope.explanation":     "Explanation of Scope 中英文.xlsx",
        }
        if action_id == "scope.project":
            # Project 工作表改到 Master Data in Speed Sage.xlsx。
            path = os.path.join(self.script_dir(), "Master Data in Speed Sage.xlsx")
            if not path or not os.path.isfile(path):
                QMessageBox.information(
                    self, "未找到文件",
                    f"未找到「Master Data in Speed Sage.xlsx」。\n"
                    "请确认该文件位于软件同目录后再查看 Project 工作表。",
                )
                return
            try:
                if os.name == "nt":
                    os.startfile(path)
                else:
                    subprocess.Popen(["xdg-open", path])
            except Exception as e:
                QMessageBox.warning(self, "打开失败", f"无法打开文件:\n{e}")
            return
        fname = targets.get(action_id)
        if not fname:
            return
        path = os.path.join(self.script_dir(), fname)
        if not os.path.isfile(path):
            QMessageBox.information(
                self, "未找到文件",
                f"未找到「{fname}」。\n请放置该文件到程序目录后再点击此按钮。",
            )
            return
        try:
            if os.name == "nt":
                os.startfile(path)
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            QMessageBox.warning(self, "打开失败", f"无法打开文件:\n{e}")

    # ------------------------------------------------------------------
    # Phase 8.2 — Excel-like header menu
    # ------------------------------------------------------------------

    def _v2_show_grid_header_menu(self, col_key: str, global_pos) -> None:
        """Open the Excel-style sort + filter menu under the clicked header."""
        if self._v2_dyn_grid is None:
            return
        try:
            from lark_pro.views.excel_header_menu import (
                ExcelHeaderMenu, HeaderFilterSpec, SORT_ASC, SORT_DESC, SORT_NONE,
            )
            from lark_pro.views.grid_columns import COLUMN_BY_KEY
        except Exception as e:
            print(f"_v2_show_grid_header_menu import warning: {e}")
            return
        col = COLUMN_BY_KEY.get(col_key)
        if col is None:
            return
        model = self._v2_dyn_grid.grid_model()
        rows = model.rows()
        # Build candidate values from currently rendered rows for this column.
        values = []
        seen = set()
        for r in rows:
            v = r.cells.get(col_key, "")
            if v is None:
                continue
            sv = str(v)
            if sv in seen:
                continue
            seen.add(sv)
            values.append(sv)
        current_sort = getattr(self, "_v2_grid_header_sorts", {}).get(col_key, SORT_NONE)
        dlg = ExcelHeaderMenu(
            col_key, col.label, values,
            current_sort=current_sort, parent=self,
        )
        dlg.move(global_pos)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        spec = dlg.result_spec()
        # Persist + apply.
        if not hasattr(self, "_v2_grid_header_filters"):
            self._v2_grid_header_filters = {}
        if not hasattr(self, "_v2_grid_header_sorts"):
            self._v2_grid_header_sorts = {}
        if spec.cleared or spec.is_empty():
            self._v2_grid_header_filters.pop(col_key, None)
            self._v2_grid_header_sorts.pop(col_key, None)
        else:
            self._v2_grid_header_filters[col_key] = spec
            if spec.sort:
                self._v2_grid_header_sorts[col_key] = spec.sort
            else:
                self._v2_grid_header_sorts.pop(col_key, None)
        self._v2_remember_header_state_for_mode()
        self._v2_apply_header_filters()

    def _v2_apply_header_filters(self) -> None:
        """Apply column-header sort + filter specs to the grid in-place."""
        if self._v2_dyn_grid is None:
            return
        rows = list(getattr(self, "_v2_base_grid_rows", None) or self._v2_dyn_grid.grid_model().rows())
        rows = self._v2_apply_header_filters_to_rows(rows)
        self._v2_dyn_grid.set_rows(rows)
        try:
            from lark_pro.views.presenter import build_footer_row
            footer = build_footer_row(rows, self._v2_dyn_grid.grid_model().columns(), self._v2_view_mode)
            self._v2_dyn_grid.set_footer_row(footer)
        except Exception as e:
            print(f"header footer rebuild warning: {e}")
        self._v2_update_header_markers()
        self.update_data_stats()

    def _v2_update_header_markers(self) -> None:
        if self._v2_dyn_grid is None:
            return
        filters = getattr(self, "_v2_grid_header_filters", {}) or {}
        sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        marked = set(filters.keys()) | set(sorts.keys())
        try:
            self._v2_dyn_grid.set_marked_header_keys(marked)
        except Exception as e:
            print(f"_v2_update_header_markers warning: {e}")
        self._v2_update_sort_status_label()

    def _v2_update_sort_status_label(self) -> None:
        lbl = getattr(self, "_v2_sort_status", None)
        if lbl is None:
            return
        sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        if not sorts:
            lbl.setText("排序：无")
            lbl.setStyleSheet("color:#5f6368;")
            lbl.setToolTip("尚未设置多级排序")
            return
        try:
            cols = self._v2_dyn_grid.grid_model().columns() if self._v2_dyn_grid else []
            label_by_key = {c.key: c.label for c in cols}
        except Exception:
            label_by_key = {}
        parts = []
        for i, (key, direction) in enumerate(sorts.items(), start=1):
            arrow = "▲" if direction != "desc" else "▼"
            parts.append(f"{i}.{label_by_key.get(key, key)}{arrow}")
        lbl.setText("排序：" + " → ".join(parts))
        lbl.setStyleSheet("color:#1A3A6C;font-weight:bold;")
        lbl.setToolTip("多级排序优先级（从左到右）。点击右侧『清空排序』可一次性清除全部排序。")

    def _v2_clear_all_header_sorts(self) -> None:
        """清空当前视角的全部多级排序条件并立即刷新。"""
        try:
            self._v2_grid_header_sorts = {}
            self._v2_remember_header_state_for_mode()
            self._v2_apply_header_filters()
            self._v2_persist_active_filters()
        except Exception as e:
            print(f"_v2_clear_all_header_sorts warning: {e}")

    def _v2_apply_header_filters_to_rows(self, rows):
        """Apply persisted v2 header filters/sorts to freshly built GridRows.

        多级排序：``_v2_grid_header_sorts`` 是按用户添加顺序排列的 dict
        ``{col_key: direction}``。优先级 = 添加顺序的反向（最早添加的为最高优先级）。
        实现：以最低优先级开始，做多次稳定排序，最终高优先级覆盖在最上层。
        """
        try:
            from lark_pro.views.excel_header_menu import SORT_ASC, SORT_DESC
        except Exception:
            SORT_ASC, SORT_DESC = "asc", "desc"
        filters = getattr(self, "_v2_grid_header_filters", {}) or {}
        sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        if not filters and not sorts:
            return rows
        # 矩阵模式下静态视角持久化的 filter/sort 列在矩阵列里不存在(键名带
        # matrix__N__ 前缀),直接套用会因为读到 "" 把全部行过滤掉。这里以
        # 当前 grid 实际列为白名单,过滤掉不适用的条目。
        try:
            current_keys = {c.key for c in (self._v2_dyn_grid.grid_model().columns() if self._v2_dyn_grid else [])}
        except Exception:
            current_keys = set()
        if current_keys:
            filters = {k: v for k, v in filters.items() if k in current_keys}
            sorts = {k: v for k, v in sorts.items() if k in current_keys}
        if not filters and not sorts:
            return rows
        if filters:
            rows = [
                r for r in rows
                if all(spec.matches(str(r.cells.get(k, ""))) for k, spec in filters.items())
            ]
        # 多级排序：先按最低优先级排序，再按更高优先级稳定排序。
        if sorts:
            ordered = list(sorts.items())  # (col_key, direction) 按用户添加顺序

            def _make_keyfn(col_key):
                def keyfn(r):
                    val = r.cells.get(col_key, "")
                    try:
                        return (0, float(str(val).replace(",", "").replace("$", "")))
                    except (ValueError, TypeError):
                        return (1, str(val).lower())
                return keyfn

            if isinstance(rows, list):
                row_list = rows
            else:
                row_list = list(rows)
            # 反向：最早添加（最高优先级）放到最后一次排序，覆盖前面的结果
            for col_key, direction in reversed(ordered):
                row_list.sort(
                    key=_make_keyfn(col_key),
                    reverse=(direction == SORT_DESC),
                )
            return row_list

        return rows

    # ------------------------------------------------------------------
    # Phase 16 — Explanation-of-Scope file import (copies into script dir)
    # ------------------------------------------------------------------

    def _v2_import_scope_file(self) -> None:
        """Import the "Explanation of Scope 中英文.xlsx" file.

        Copies the user-selected file to the script directory under the
        canonical name expected by ``CostCodeIndex.load``; subsequent
        loads pick it up automatically.
        """
        import shutil
        path, _ = QFileDialog.getOpenFileName(
            self, "选择科目释义文件", self.script_dir(),
            "Excel Files (*.xlsx *.xls)",
        )
        if not path:
            return
        target = os.path.join(self.script_dir(), "Explanation of Scope 中英文.xlsx")
        try:
            if os.path.abspath(path) != os.path.abspath(target):
                shutil.copy2(path, target)
        except Exception as e:
            QMessageBox.warning(self, "导入科目释义", f"复制文件失败:\n{e}")
            return
        try:
            from lark_pro.cost_code import load_cost_codes
            self._lark_pro_cost_codes = load_cost_codes(self.script_dir())
        except Exception as e:
            QMessageBox.warning(self, "导入科目释义", f"加载新文件失败:\n{e}")
            return
        QMessageBox.information(
            self, "导入成功",
            f"已导入科目释义并加载，共 {len(self._lark_pro_cost_codes.ordered):,} 条。",
        )
        try:
            from lark_pro.db import SettingsDAO
            if self._lark_pro_db is not None:
                SettingsDAO(self._lark_pro_db).set("scope.explanation.path", target)
                SettingsDAO(self._lark_pro_db).set("scope.explanation.updated_at", datetime.now().isoformat())
        except Exception as e:
            print(f"scope settings warning: {e}")
        try:
            self._cloud_sync_action(direction="sync.upload")
        except Exception as e:
            print(f"scope cloud upload warning: {e}")
        self._v2_refresh_grid()

    def _show_scope_file_menu(self, button, pos) -> None:
        menu = QMenu(self)
        menu.addAction("打开当前版本", self.open_scope_excel)
        menu.addAction("更换科目释义版本…", self._v2_import_scope_file)
        menu.exec(button.mapToGlobal(pos))

    # ------------------------------------------------------------------
    # Phase 6.2 — Budget file import
    # ------------------------------------------------------------------

    def _v2_import_budget_file(self) -> None:
        """Top-toolbar "手动导入 → Budget 文件" entry point.

        Auto-detects column headers; falls back to a manual mapping dialog
        when the required ``cost_code`` column can't be located.
        """
        if self._lark_pro_db is None:
            QMessageBox.warning(self, "导入 Budget", "数据库未初始化，无法导入。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Budget 文件", self.script_dir(),
            "Tabular Files (*.xlsx *.xls *.csv);;Excel Files (*.xlsx *.xls);;CSV Files (*.csv)",
        )
        if not path:
            return
        try:
            from lark_pro.services.budget_import import import_budget_file
        except Exception as e:
            QMessageBox.critical(self, "导入 Budget", f"加载导入模块失败:\n{e}")
            return

        report = import_budget_file(
            path,
            self._lark_pro_db,
            valid_cost_codes=self._v2_valid_cost_codes(),
        )
        if report.needs_manual_mapping:
            try:
                from lark_pro.views.column_mapping_dialog import (
                    ColumnMappingDialog, TargetSpec,
                )
                targets = [
                    TargetSpec("cost_code",  "Cost Code", required=True,
                               hint="例如 01-00-0000"),
                    TargetSpec("item",       "预算清单项"),
                    TargetSpec("description", "清单说明"),
                    TargetSpec("quantity",   "工程量"),
                    TargetSpec("unit",       "单位"),
                    TargetSpec("unit_price", "单价"),
                    TargetSpec("budget",     "预算金额"),
                    TargetSpec("remark",     "备注"),
                ]
                dlg = ColumnMappingDialog(report.source_columns, targets,
                                          title="Budget 列匹配", parent=self)
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
                column_map = {k: v for k, v in dlg.selection().items() if v}
                report = import_budget_file(
                    path,
                    self._lark_pro_db,
                    column_map=column_map,
                    valid_cost_codes=self._v2_valid_cost_codes(),
                )
            except Exception as e:
                QMessageBox.critical(self, "导入 Budget", f"列匹配失败:\n{e}")
                return

        if report.errors:
            QMessageBox.warning(self, "导入 Budget",
                                "导入失败:\n" + "\n".join(report.errors))
            return
        QMessageBox.information(
            self, "导入完成",
            f"已导入 {report.rows_imported:,} 行（跳过 {report.rows_skipped:,} 行）。\n\n"
            "识别到的列映射:\n" + "\n".join(
                f"  • {k}: {v}" for k, v in report.matched_columns.items()
            ),
        )
        self._v2_refresh_grid()

    def _v2_import_external_cost_file(self) -> None:
        if self._lark_pro_db is None:
            QMessageBox.warning(self, "导入线上动态成本", "数据库未初始化，无法导入。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择线上动态成本文件",
            self.script_dir(),
            "Tabular Files (*.xlsx *.xls *.csv);;Excel Files (*.xlsx *.xls);;CSV Files (*.csv)",
        )
        if not path:
            return
        self._start_data_source_import("file", path)

    def _v2_import_external_cost_feishu(self) -> None:
        if self._lark_pro_db is None:
            QMessageBox.warning(self, "导入飞书数据源", "数据库未初始化，无法导入。")
            return
        url, ok = QInputDialog.getText(
            self,
            "飞书线上动态成本链接",
            "请输入飞书 base/wiki/sheets 表格链接：",
        )
        if not ok or not clean_text(url):
            return
        app_id = ""
        app_secret = ""
        try:
            from lark_pro.services.data_sources import load_feishu_credentials, store_feishu_credentials
            app_id, app_secret = load_feishu_credentials()
            if not app_id:
                app_id, ok = QInputDialog.getText(self, "飞书鉴权", "请输入 Feishu/Lark App ID：")
                if not ok or not clean_text(app_id):
                    return
            if not app_secret:
                app_secret, ok = QInputDialog.getText(
                    self,
                    "飞书鉴权",
                    "请输入 Feishu/Lark App Secret：",
                    QLineEdit.EchoMode.Password,
                )
                if not ok or not clean_text(app_secret):
                    return
            store_feishu_credentials(clean_text(app_id), clean_text(app_secret))
        except Exception as e:
            QMessageBox.warning(self, "飞书鉴权", f"读取或保存飞书凭据失败：\n{e}")
            return
        self._start_data_source_import("feishu", clean_text(url), app_id=clean_text(app_id), app_secret=clean_text(app_secret))

    def _start_data_source_import(self, mode: str, value: str, *, app_id: str = "", app_secret: str = "") -> None:
        if self._data_source_import_worker is not None and self._data_source_import_worker.isRunning():
            QMessageBox.information(self, "数据源导入", "已有数据源导入任务正在运行，请稍候。")
            return
        worker = DataSourceImportWorker(
            mode,
            value,
            self._lark_pro_db,
            source_key="scope.dynamic_cost",
            app_id=app_id,
            app_secret=app_secret,
            valid_cost_codes=self._v2_valid_cost_codes(),
            parent=self,
        )
        self._data_source_import_worker = worker
        dlg = QProgressDialog("正在导入并校验数据源…", "取消", 0, 0, self)
        dlg.setWindowTitle("数据源导入")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.canceled.connect(worker.requestInterruption)
        self._data_source_import_progress = dlg
        worker.finished_ok.connect(self._on_data_source_import_finished)
        worker.failed.connect(self._on_data_source_import_failed)
        worker.finished.connect(lambda: setattr(self, "_data_source_import_worker", None))
        worker.finished.connect(lambda: self._data_source_import_progress.close() if self._data_source_import_progress else None)
        worker.start()
        dlg.show()

    def _on_data_source_import_finished(self, report) -> None:
        try:
            self._load_source_meta()
            self._v2_mark_db_dirty(refresh_inputs=True, contracts=False)
            QMessageBox.information(
                self,
                "数据源导入完成",
                f"已导入 {report.rows_imported:,} 行线上动态成本（跳过 {report.rows_skipped:,} 行）。\n\n"
                "识别到的列映射:\n" + "\n".join(
                    f"  • {k}: {v}" for k, v in report.matched_columns.items()
                ),
            )
            self._v2_refresh_grid()
        except Exception as e:
            QMessageBox.warning(self, "数据源导入", f"导入后刷新失败：\n{e}")

    def _on_data_source_import_failed(self, message: str) -> None:
        self._load_source_meta()
        QMessageBox.warning(self, "数据源导入失败", message or "未知错误")

    # ------------------------------------------------------------------
    # Phase 5 — Contract engine bridge for the presenter
    # ------------------------------------------------------------------

    def _v2_load_budgets(self) -> dict:
        """Return presenter budget mapping keyed by (project_key, cost_code)."""
        return self._v2_cached_refresh_input("budgets", self._v2_load_budgets_uncached)

    def _v2_load_budgets_uncached(self) -> dict:
        if self._lark_pro_db is None:
            return {}
        try:
            rows = self._lark_pro_db.fetchall("SELECT * FROM budgets")
            return {
                (str(r["project_key"] or "*"), str(r["cost_code"] or "")): dict(r)
                for r in rows
                if r["cost_code"]
            }
        except Exception as e:
            print(f"_v2_load_budgets warning: {e}")
            return {}

    def _v2_load_external_costs(self) -> dict:
        """Return imported online dynamic-cost snapshots keyed by Cost Code."""
        return self._v2_cached_refresh_input("external_costs", self._v2_load_external_costs_uncached)

    def _v2_load_external_costs_uncached(self) -> dict:
        if self._lark_pro_db is None:
            return {}
        try:
            from lark_pro.db import ExternalCostSnapshotDAO
            return ExternalCostSnapshotDAO(self._lark_pro_db).all_latest()
        except Exception as e:
            print(f"_v2_load_external_costs warning: {e}")
            return {}

    def _v2_valid_cost_codes(self) -> set:
        try:
            if self._lark_pro_cost_codes is None:
                from lark_pro.cost_code import load_cost_codes
                self._lark_pro_cost_codes = load_cost_codes(self.script_dir())
            return {entry.code for entry in self._lark_pro_cost_codes.ordered if entry.code}
        except Exception:
            return set()

    def _v2_analysis_overrides(self) -> dict:
        return self._v2_cached_refresh_input("analysis_overrides", self._v2_analysis_overrides_uncached)

    def _v2_analysis_overrides_uncached(self) -> dict:
        if self._lark_pro_db is None:
            return {}
        try:
            import json as _json
            from lark_pro.db import SettingsDAO
            raw = SettingsDAO(self._lark_pro_db).get("analysis_overrides")
            data = _json.loads(raw) if raw else {}
            return data if isinstance(data, dict) else {}
        except Exception as e:
            print(f"_v2_analysis_overrides warning: {e}")
            return {}

    def _v2_save_analysis_override(self, row_id: str, col_key: str, value: str) -> None:
        if self._lark_pro_db is None:
            return
        try:
            import json as _json
            from lark_pro.db import SettingsDAO
            dao = SettingsDAO(self._lark_pro_db)
            raw = dao.get("analysis_overrides")
            data = _json.loads(raw) if raw else {}
            if not isinstance(data, dict):
                data = {}
            row = data.setdefault(str(row_id), {})
            row[str(col_key)] = str(value or "")
            dao.set("analysis_overrides", _json.dumps(data, ensure_ascii=False))
            self._v2_mark_db_dirty(refresh_inputs=True, contracts=False)
        except Exception as e:
            print(f"_v2_save_analysis_override warning: {e}")

    def _v2_build_contracts_by_row(self, split_engine, records=None) -> dict:
        """Return a ``row_id -> contract dict`` mapping the presenter accepts.

        Each contract dict has keys consumed by ``presenter._populate``:
        ``name``, ``total_amount``, ``amount``, ``kind``,
        ``standalone_change``, ``paid``, ``cum_ratio``, ``remaining``,
        ``overpaid``, ``amount_confirmed``.
        """
        out: dict = {}
        if self._lark_pro_db is None:
            return out
        try:
            from lark_pro.contract_engine import ContractEngine
            if not hasattr(self, "_lark_pro_contract_engine") \
                    or self._lark_pro_contract_engine is None:
                self._lark_pro_contract_engine = ContractEngine(self._lark_pro_db)
                self._lark_pro_contract_engine.reload()
            eng = self._lark_pro_contract_engine
            gen = int(getattr(self, "_v2_db_generation", 0))
            split_count = len(getattr(split_engine, "all_rows", {}) or {})
            cache_key = (gen, split_count, len(getattr(eng, "contract_for_row", {}) or {}))
            cached = getattr(self, "_v2_contracts_by_row_cache", None)
            if cached and cached.get("key") == cache_key:
                all_out = cached.get("rows") or {}
            else:
                start = time.perf_counter()
                aggs = eng.aggregate(split_engine.all_rows)
                all_out: dict = {}
                for agg in aggs:
                    cell = {
                        "contract_id": agg.contract_id,
                        "name": agg.name,
                        "total_amount": agg.total_amount,
                        "amount": agg.primary_change_amount,
                        "cost_code": agg.cost_code,
                        "kind": agg.kind,
                        "standalone_change": agg.standalone_change,
                        "paid": agg.cum_paid,
                        "cum_ratio": agg.cum_ratio,
                        "remaining": agg.remaining,
                        "overpaid": agg.overpaid,
                        "amount_confirmed": agg.amount_confirmed,
                        # 项目 8.4 — 把 ContractAggregate.planned_amount 透传给
                        # presenter，让 contract_planned 单元格显示该值。
                        "planned_no": getattr(agg, "planned_no", ""),
                        "planned_name": getattr(agg, "planned_name", ""),
                        "planned_amount": agg.planned_amount,
                        "split_subject": agg.split_subject,
                        "split_amount": agg.split_amount,
                        "splits": list(getattr(eng, "splits_by_contract", {}).get(agg.contract_id, []) or []),
                    }
                    for rid in agg.row_ids:
                        all_out[rid] = cell
                self._v2_contracts_by_row_cache = {"key": cache_key, "rows": all_out}
                self._v2_perf("v2_refresh.contract_aggregate", start, rows=len(all_out), splits=split_count)
            if records is not None:
                visible_ids = set()
                for rec in records:
                    for sr in split_engine.rows_by_record.get(rec.record_id, []) or []:
                        visible_ids.add(sr.row_id)
                return {rid: all_out[rid] for rid in visible_ids if rid in all_out}
            return dict(all_out)
        except Exception as e:
            print(f"_v2_build_contracts_by_row warning: {e}")
        return out

    # ------------------------------------------------------------------
    # Phase 14.1 — Save user edits back to Lark&Ramp.xlsm
    # ------------------------------------------------------------------

    def _v2_save_local(self) -> None:
        """Persist user-modified cells back to the active workbook.

        Reads from ``cell_state`` (is_user_modified=1) and rewrites the
        matching cells in ``Lark&Ramp_total``. The source path is the same
        one the loader used (`self._lark_pro_excel_path`).

        Phase 4.5 — runs ``split_engine.validate_for_save`` before writing
        and refuses to save if any record has < 2 二级 / < 2 三级 rows.
        """
        excel_path = getattr(self, "_lark_pro_excel_path", "") or ""
        if not excel_path:
            QMessageBox.warning(
                self, "保存至本地",
                "尚未加载任何 Lark&Ramp 文件，无法保存。",
            )
            return
        if self._lark_pro_db is None:
            QMessageBox.warning(self, "保存至本地", "数据库未初始化。")
            return
        records = getattr(self, "_lark_pro_records", None) or []
        if not records:
            QMessageBox.warning(self, "保存至本地", "尚未加载任何记录。")
            return

        # Phase 4.5 — block saves while split-row counts are invalid.
        engine = getattr(self, "_lark_pro_split_engine", None)
        if engine is not None:
            try:
                issues = engine.validate_for_save()
            except Exception as e:
                print(f"validate_for_save warning: {e}")
                issues = []
            if issues:
                preview = "\n".join(f"• {iss.message}" for iss in issues[:10])
                more = f"\n... 共 {len(issues)} 条" if len(issues) > 10 else ""
                QMessageBox.warning(
                    self, "保存前需修复",
                    "拆分行结构不完整，请修复后再保存：\n\n" + preview + more,
                )
                return

        reply = QMessageBox.question(
            self, "保存至本地",
            f"将把所有用户修改保存回:\n{excel_path}\n\n"
            "原文件会先备份。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            from lark_pro.services.local_save import save_user_edits_to_workbook
        except Exception as e:
            QMessageBox.critical(self, "保存至本地", f"加载保存模块失败:\n{e}")
            return

        # Heavy openpyxl roundtrip can block the UI on big files. Wrap in a
        # busy cursor so the user sees feedback.
        from PyQt6.QtGui import QGuiApplication
        from PyQt6.QtCore import Qt as _Qt
        QGuiApplication.setOverrideCursor(_Qt.CursorShape.WaitCursor)
        try:
            report = save_user_edits_to_workbook(
                excel_path, records, self._lark_pro_db,
            )
        finally:
            QGuiApplication.restoreOverrideCursor()

        if report.ok:
            QMessageBox.information(self, "保存成功", report.summary())
        else:
            QMessageBox.warning(self, "保存提示", report.summary())

    # ------------------------------------------------------------------
    # Phase 19 — Cloud sync UI bridge (stub)
    # ------------------------------------------------------------------

    def _cloud_sync_action(self, *, direction: str) -> None:
        """Handle ``sync.upload`` / ``sync.pull`` toolbar actions.

        Lazily builds the ``CloudClient`` from ``lark_pro.services.cloud``;
        prompts for login if not authenticated. The actual push / pull
        implementation lives in CloudClient — this wrapper just translates
        between PyQt widgets and the service layer.
        """
        client = None
        try:
            from lark_pro.services.cloud import CloudClient
            if self._lark_pro_db is not None:
                client = CloudClient(self._lark_pro_db)
                client.restore_user_from_settings()
        except Exception as e:
            print(f"CloudClient init warning: {e}")

        # Authenticate first if needed.
        if client is None or not client.is_logged_in:
            try:
                from lark_pro.views.cloud_login_dialog import CloudLoginDialog
                dlg = CloudLoginDialog(client=client, parent=self)
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
            except Exception as e:
                QMessageBox.warning(self, "云端同步", f"无法打开登录对话框：\n{e}")
                return
            if client is None or not client.is_logged_in:
                # Either supabase isn't installed (stub case) or the user
                # cancelled. The dialog already showed the appropriate hint.
                return

        # Perform the sync. For now we just show the result counts — a
        # dedicated conflict-resolution UI ships in a later batch.
        try:
            if direction == "upload":
                pushed = client.push_local_changes()
                QMessageBox.information(
                    self, "上传完成",
                    f"已推送 {pushed} 个修改到云端。"
                    if pushed else "没有需要上传的修改。",
                )
            else:
                applied, conflicts = client.pull_remote_changes()
                msg = f"已同步 {applied} 个云端修改。"
                if conflicts:
                    msg += f"\n冲突 {len(conflicts)} 条，请在审阅面板处理。"
                QMessageBox.information(self, "同步完成", msg)
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.warning(self, "云端同步", str(e))

    def _v2_on_cell_edited(self, row_id, col_key, old, new):
        """Bridge from Grid.cellEdited to QUndoStack + CellStateDAO."""
        if self._v2_silent_undo:
            return
        if str(row_id or "").startswith("contractsplit-"):
            self._v2_save_contract_split_row(row_id, col_key, old, new)
            self._v2_refresh_grid()
            return
        record_id = self._v2_row_id_to_record_id(row_id)
        if record_id < 0:
            if col_key in {
                "metric_qty", "metric_unit", "metric_area_type", "metric_area",
                "subject_unincurred_dynamic_cost", "subject_unincurred_remark",
            }:
                self._v2_save_analysis_override(row_id, col_key, new)
                self._v2_refresh_grid()
            return
        if self._v2_undo_stack is None:
            self._v2_write_cell(record_id, col_key, new, row_id=row_id, old_value=old)
            return
        cmd = CellEditCommand(self, record_id, col_key, old, new, row_id=row_id)
        # push() calls redo() once which writes the value.
        self._v2_undo_stack.push(cmd)

    def _v2_write_cell(self, record_id, col_key, value, row_id=None, old_value=None):
        """Persist a single cell value and refresh the affected row.

        Called from ``CellEditCommand.redo()`` / ``undo()``. Only persists
        through ``CellStateDAO`` when the column is one of the lark_pro schema
        keys; otherwise the value lives only in the in-memory grid (e.g.
        contract_name will move to a dedicated table in Batch C).
        """
        from lark_pro.schema import EDITABLE_KEYS
        rec = self._record_by_id(record_id)
        if rec is None:
            return
        split_col_to_engine = {
            "project_name": "project_name",
            "sw_cost_code": "cost_code",
            "split_amount": "split_amount",
        }
        # 项目 1.5: 把 grid 列名映射到 lark_pro Record schema 列名。
        # 数据展示栏的「项目名称」列 key=project_name → schema sw_project_addr。
        col_key_to_schema = {
            "project_name": "sw_project_addr",
            "sw_cost_code": "sw_cost_code",
            "split_amount": "sw_split_amount",
        }
        schema_key = col_key_to_schema.get(col_key, col_key)
        self._v2_cost_summary_cache = None
        self._v2_silent_undo = True
        try:
            eng = getattr(self, "_lark_pro_split_engine", None)
            if (
                eng is not None
                and row_id in getattr(eng, "all_rows", {})
                and col_key in split_col_to_engine
            ):
                try:
                    split_row = eng.all_rows.get(row_id)
                    original_value = self._v2_split_cell_value(split_row, col_key)
                    propagations = eng.on_cell_changed(
                        row_id,
                        split_col_to_engine[col_key],
                        "" if old_value is None else str(old_value),
                        value,
                    )
                    self._v2_persist_split_records([record_id])
                    self._v2_log_adjustment(
                        record_id=record_id,
                        row_id=row_id,
                        column_key=col_key,
                        original_value=original_value,
                        old_value=old_value,
                        new_value=value,
                    )
                    for p in propagations or []:
                        if getattr(p, "op", "") == "warn" and getattr(p, "message", ""):
                            QMessageBox.warning(self, "拆分行调整", p.message)
                except Exception as e:
                    print(f"split row write failed for {row_id}/{col_key}: {e}")
            elif schema_key in EDITABLE_KEYS:
                original_value = rec.raw_get(schema_key) if hasattr(rec, "raw_get") else rec.get(schema_key)
                # Update the in-memory Record and persist the override.
                rec.effective[schema_key] = value
                try:
                    from lark_pro.db import CellStateDAO
                    CellStateDAO(self._lark_pro_db).upsert(record_id, schema_key, value, source="user")
                except Exception as e:
                    print(f"CellStateDAO.upsert failed for {schema_key}: {e}")
                # Mirror to the legacy dict so downloads / legacy table reflect
                # the edit too.
                self._mirror_record_to_legacy(rec)
                # If projects/cost-codes changed, the splits may need
                # recomputation. Do a cheap re-auto-split.
                if schema_key in {"sw_project_addr", "sw_cost_code", "amount"} and self._lark_pro_split_engine is not None:
                    try:
                        self._lark_pro_split_engine.auto_split(rec)
                        if self._lark_pro_split_cache is not None:
                            excel_path = (
                                getattr(self, "_lark_pro_excel_path", None)
                                or getattr(self, "excel_path", "")
                            )
                            if excel_path:
                                self._lark_pro_split_cache.update_for_records(
                                    excel_path, self._lark_pro_split_engine, [record_id]
                                )
                    except Exception as e:
                        print(f"auto_split/cache refresh failed: {e}")
                # 项目 1.5: 用户输入了 Project 工作表中没有的新项目名称，
                # 持久化到 settings.custom_projects 让下次下拉也能看到。
                if schema_key == "sw_project_addr":
                    self._register_custom_project_value(value)
                self._v2_log_adjustment(
                    record_id=record_id,
                    row_id=row_id or str(record_id),
                    column_key=col_key,
                    original_value=original_value,
                    old_value=old_value,
                    new_value=value,
                )
            elif schema_key in {
                "desc_cost_code", "desc_project_addr", "desc_reason", "desc_details",
                "amount", "flow_split_amount", "flow_type", "request_no", "status",
                "payer", "payee", "has_attachment", "url", "attachment_count",
                "d_door_numbers", "fg_door_numbers", "split_row_type", "split_basis",
            }:
                print(f"ignored read-only grid write: {col_key} -> {schema_key}")
            # 项目 8.5: contract_planned 编辑回写到 ContractEngine。
            elif col_key == "contract_planned":
                self._v2_save_contract_planned(record_id, value)
                self._v2_log_adjustment(
                    record_id=record_id, row_id=row_id or str(record_id), column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value, new_value=value,
                )
            elif col_key in {"contract_planned_no", "contract_planned_name"}:
                self._v2_save_contract_planned_text(record_id, col_key, value, row_id=row_id)
                self._v2_log_adjustment(
                    record_id=record_id, row_id=row_id or str(record_id), column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value, new_value=value,
                )
            elif col_key == "contract_name":
                self._v2_save_contract_name(record_id, value, row_id=row_id)
                self._v2_log_adjustment(
                    record_id=record_id, row_id=row_id or str(record_id), column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value, new_value=value,
                )
            elif col_key == "contract_amount":
                self._v2_save_contract_amount(record_id, value, row_id=row_id)
                self._v2_log_adjustment(
                    record_id=record_id, row_id=row_id or str(record_id), column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value, new_value=value,
                )
            elif col_key in {"contract_split_subject", "contract_split_amount"}:
                self._v2_save_contract_split(record_id, col_key, value, row_id=row_id)
                self._v2_log_adjustment(
                    record_id=record_id, row_id=row_id or str(record_id), column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value, new_value=value,
                )
            elif col_key in {"contract_kind", "contract_standalone"}:
                self._v2_save_contract_flags(record_id, col_key, value, row_id=row_id)
                self._v2_log_adjustment(
                    record_id=record_id, row_id=row_id or str(record_id), column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value, new_value=value,
                )
            # Always refresh the grid so the displayed cell value matches.
            self._v2_mark_db_dirty(refresh_inputs=True, contracts=True)
            self._v2_refresh_grid()
        finally:
            self._v2_silent_undo = False

    def _v2_persist_split_records(self, record_ids) -> None:
        """Persist edited split rows to the incremental split cache."""
        cache = getattr(self, "_lark_pro_split_cache", None)
        engine = getattr(self, "_lark_pro_split_engine", None)
        if cache is None or engine is None:
            return
        excel_path = (
            getattr(self, "_lark_pro_excel_path", None)
            or getattr(self, "excel_path", "")
        )
        if not excel_path:
            return
        try:
            cache.update_for_records(excel_path, engine, list(dict.fromkeys(record_ids or [])))
        except Exception as e:
            print(f"split cache update warning: {e}")

    def _v2_open_current_project_split_parents(self) -> None:
        """Open a live editable window for split parent rows in current filters."""
        if not USE_NEW_GRID or self._v2_dyn_grid is None:
            return
        engine = getattr(self, "_lark_pro_split_engine", None)
        cost_codes = getattr(self, "_lark_pro_cost_codes", None)
        if engine is None or cost_codes is None:
            return
        if self._v2_filtered_ids is None:
            records = list(getattr(self, "_lark_pro_records", []) or [])
        else:
            ids = set(self._v2_filtered_ids)
            records = [r for r in self._lark_pro_records if r.record_id in ids]
        if not records:
            QMessageBox.information(self, "\u62c6\u5206\u9875\u9762", "\u5f53\u524d\u7b5b\u9009\u4e0b\u6ca1\u6709\u53ef\u5c55\u793a\u7684\u6570\u636e\u3002")
            return
        self._v2_ensure_splits_for_records(records)

        allowed = set()
        for rec in records:
            rows = engine.rows_by_record.get(rec.record_id, [])
            child_parent_ids = {r.parent_row_id for r in rows if getattr(r, "parent_row_id", None)}
            if not child_parent_ids:
                continue
            frontier = list(child_parent_ids)
            allowed.update(child_parent_ids)
            while frontier:
                parent_id = frontier.pop()
                for r in rows:
                    if r.parent_row_id == parent_id and r.row_id not in allowed:
                        allowed.add(r.row_id)
                        frontier.append(r.row_id)
        if not allowed:
            QMessageBox.information(self, "\u62c6\u5206\u9875\u9762", "\u5f53\u524d\u7b5b\u9009\u9879\u76ee\u6ca1\u6709\u88ab\u62c6\u5206\u884c\u3002")
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("\u5f53\u524d\u9879\u76ee\u6240\u6709\u88ab\u62c6\u5206\u884c")
        dlg.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        dlg.resize(1400, 820)
        layout = QVBoxLayout(dlg)
        hint = QLabel("\u5c55\u793a\u5f53\u524d\u7b5b\u9009\u9879\u76ee\u6d89\u53ca\u7684\u6240\u6709\u88ab\u62c6\u5206\u884c\u53ca\u5176\u62c6\u5206\u884c\uff1b\u7f16\u8f91\u4f1a\u540c\u6b65\u56de\u4e3b\u6570\u636e\u5c55\u793a\u680f\u3002")
        hint.setStyleSheet("color:#5f6368;background:#f1f3f4;border-radius:4px;padding:4px 8px;")
        layout.addWidget(hint)
        tools = QHBoxLayout()
        btn_find = QPushButton("Ctrl+F 检索/替换", dlg)
        tools.addWidget(btn_find)
        btn_translate = QPushButton("翻译所选单元格", dlg)
        btn_translate.clicked.connect(lambda: self._v2_on_toolbar_action("translate.cell", {}))
        tools.addWidget(btn_translate)
        btn_columns = QPushButton("列显示/隐藏", dlg)
        btn_columns.clicked.connect(self._v2_open_column_dialog)
        tools.addWidget(btn_columns)
        tools.addStretch()
        layout.addLayout(tools)
        from lark_pro.views.grid import Grid
        grid = Grid(dropdown_provider=self._dropdown_options, parent=dlg)
        layout.addWidget(grid, 1)
        dlg.grid = grid

        def open_local_search():
            sd = getattr(dlg, "_search_dialog", None)
            if sd is None:
                sd = SearchDialog(dlg, target_grid=grid)
                dlg._search_dialog = sd
            sd.show()
            sd.raise_()
            sd.activateWindow()

        btn_find.clicked.connect(open_local_search)
        QShortcut(QKeySequence("Ctrl+F"), dlg, open_local_search)

        def refresh_rows():
            try:
                from lark_pro.views.presenter import build_rows
                all_ids = {
                    sr.row_id
                    for rec in records
                    for sr in engine.rows_by_record.get(rec.record_id, [])
                }
                hide_ids = all_ids - allowed
                rows = build_rows(
                    records,
                    engine,
                    cost_codes,
                    view_mode=self._v2_view_mode,
                    contracts_by_row=self._v2_build_contracts_by_row(engine),
                    budgets=self._v2_load_budgets(),
                    external_costs=self._v2_load_external_costs(),
                    hide_split_row_ids=hide_ids,
                    flow_group_by_cost_code=self._v2_flow_group_by_cost_code,
                    user_modified_cells=self._v2_user_modified_cells(),
                    adjustment_logs=self._v2_adjustment_logs(),
                    analysis_overrides=self._v2_analysis_overrides(),
                    metric_mode=getattr(self, "_v2_metric_mode", "unit_price"),
                )
                grid.set_view_mode(self._v2_view_mode, hidden_keys=self._v2_hidden_keys)
                grid.set_rows(rows)
            except Exception as e:
                print(f"split parent dialog refresh warning: {e}")

        def on_edited(row_id, col_key, old, new):
            self._v2_on_cell_edited(row_id, col_key, old, new)
            refresh_rows()

        grid.cellEdited.connect(on_edited)
        grid.contextRequest.connect(self._v2_grid_context_stub)
        grid.headerMenuRequested.connect(self._v2_show_grid_header_menu)
        grid.rowDoubleClicked.connect(self._v2_on_row_double_clicked)
        refresh_rows()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        if not hasattr(self, "_v2_split_parent_dialogs"):
            self._v2_split_parent_dialogs = []
        self._v2_split_parent_dialogs.append(dlg)
        dlg.finished.connect(
            lambda _=None, d=dlg: self._v2_split_parent_dialogs.remove(d)
            if d in self._v2_split_parent_dialogs else None
        )

    def _v2_save_contract_name(self, record_id, value, row_id=None):
        """Persist 合同名称 edits to ContractEngine so refresh keeps the value."""
        try:
            engine = getattr(self, "_lark_pro_contract_engine", None)
            if engine is None:
                return
            split_engine = self._lark_pro_split_engine
            if split_engine is None:
                return
            target_row_ids = []
            if row_id and row_id in split_engine.all_rows:
                target_row_ids = [row_id]
            else:
                target_row_ids = [sr.row_id for sr in split_engine.rows_by_record.get(record_id, [])]
            if not target_row_ids:
                return
            name = clean_text(value)
            if name:
                engine.assign(target_row_ids, name)
            else:
                engine.unassign(target_row_ids)
        except Exception as e:
            print(f"_v2_save_contract_name warning: {e}")

    def _v2_save_contract_planned(self, record_id, value):
        """项目 8.5 — 把「合约规划金额」写回 ContractEngine.set_planned_amount。"""
        try:
            engine = getattr(self, "_lark_pro_contract_engine", None)
            if engine is None:
                return
            split_engine = self._lark_pro_split_engine
            if split_engine is None:
                return
            # 找该 record 的任一 split row 关联的合同。
            target_meta = None
            try:
                rows = split_engine.rows_by_record.get(record_id) or []
                for sr in rows:
                    meta = engine.contract_for(sr.row_id)
                    if meta is not None:
                        target_meta = meta
                        break
            except Exception:
                pass
            if target_meta is None:
                return
            try:
                amount = float(value) if str(value).strip() else None
            except (TypeError, ValueError):
                amount = None
            engine.set_planned_amount(target_meta.contract_id, amount)
        except Exception as e:
            print(f"_v2_save_contract_planned warning: {e}")

    def _v2_save_contract_planned_text(self, record_id, col_key, value, row_id=None):
        try:
            engine = getattr(self, "_lark_pro_contract_engine", None)
            meta = self._v2_contract_meta_for_row(record_id, row_id=row_id)
            if engine is None or meta is None:
                return
            text = clean_text(value)
            if col_key == "contract_planned_no":
                engine.set_planned_no(meta.contract_id, text)
            else:
                engine.set_planned_name(meta.contract_id, text)
        except Exception as e:
            print(f"_v2_save_contract_planned_text warning: {e}")

    def _v2_contract_meta_for_row(self, record_id, row_id=None):
        engine = getattr(self, "_lark_pro_contract_engine", None)
        split_engine = getattr(self, "_lark_pro_split_engine", None)
        if engine is None or split_engine is None:
            return None
        if row_id and row_id in split_engine.all_rows:
            meta = engine.contract_for(row_id)
            if meta is not None:
                return meta
        for sr in split_engine.rows_by_record.get(record_id, []) or []:
            meta = engine.contract_for(sr.row_id)
            if meta is not None:
                return meta
        return None

    def _v2_save_contract_amount(self, record_id, value, row_id=None):
        try:
            engine = getattr(self, "_lark_pro_contract_engine", None)
            meta = self._v2_contract_meta_for_row(record_id, row_id=row_id)
            if engine is None or meta is None:
                return
            try:
                amount = float(str(value).replace(",", "")) if str(value).strip() else None
            except (TypeError, ValueError):
                QMessageBox.warning(self, "合同金额", "请输入有效数字。")
                return
            engine.set_amount_override(meta.contract_id, amount)
        except Exception as e:
            print(f"_v2_save_contract_amount warning: {e}")

    def _v2_save_contract_split(self, record_id, col_key, value, row_id=None):
        try:
            engine = getattr(self, "_lark_pro_contract_engine", None)
            meta = self._v2_contract_meta_for_row(record_id, row_id=row_id)
            if engine is None or meta is None:
                return
            subject = ""
            amount = None
            if col_key == "contract_split_subject":
                subject = clean_text(value)
            else:
                try:
                    amount = float(str(value).replace(",", "")) if str(value).strip() else None
                except (TypeError, ValueError):
                    QMessageBox.warning(self, "合同金额拆分", "请输入有效数字。")
                    return
            # Preserve the other half of the split row when editing one cell.
            try:
                splits = getattr(engine, "splits_by_contract", {}).get(meta.contract_id) or []
                if splits:
                    old_subject, old_amount = splits[0]
                    if col_key != "contract_split_subject":
                        subject = old_subject
                    if col_key != "contract_split_amount":
                        amount = old_amount
            except Exception:
                pass
            split_rows = []
            for old_subject, old_amount in getattr(engine, "splits_by_contract", {}).get(meta.contract_id, []) or []:
                if old_subject != subject:
                    split_rows.append((old_subject, old_amount))
            if subject:
                split_rows.append((subject, amount))
            split_total = sum(parse_amount(a) for _, a in split_rows if a is not None)
            contract_limit = meta.amount_override
            if contract_limit is None:
                try:
                    aggs = engine.aggregate(getattr(self._lark_pro_split_engine, "all_rows", {}))
                    match = next((a for a in aggs if a.contract_id == meta.contract_id), None)
                    contract_limit = match.primary_change_amount if match is not None else None
                except Exception:
                    contract_limit = None
            if contract_limit is not None and split_total > float(contract_limit) + 0.01:
                QMessageBox.warning(
                    self,
                    "合同金额拆分",
                    f"合同金额拆分合计 {split_total:,.2f} 不能大于主合同/变更合同金额 {float(contract_limit):,.2f}。",
                )
                return
            engine.set_split(meta.contract_id, subject, amount)
        except Exception as e:
            print(f"_v2_save_contract_split warning: {e}")

    def _v2_save_contract_split_row(self, row_id: str, col_key: str, old_value, value) -> None:
        if col_key not in {"contract_split_subject", "contract_split_amount"}:
            return
        try:
            engine = getattr(self, "_lark_pro_contract_engine", None)
            if engine is None:
                return
            rest = str(row_id).replace("contractsplit-", "", 1)
            contract_id, _idx = rest.rsplit("-", 1)
            model = self._v2_dyn_grid.grid_model() if self._v2_dyn_grid is not None else None
            row = next((r for r in model.rows() if r.row_id == row_id), None) if model is not None else None
            old_subject = clean_text((row.cells.get("contract_split_subject") if row else "") or old_value)
            if col_key == "contract_split_subject":
                new_subject = clean_text(value)
                old_amount = parse_amount(row.cells.get("contract_split_amount", "")) if row else None
                if old_subject and old_subject != new_subject and hasattr(engine, "delete_split"):
                    engine.delete_split(contract_id, old_subject)
                if new_subject:
                    engine.set_split(contract_id, new_subject, old_amount)
            else:
                subject = old_subject
                amount = float(str(value).replace(",", "")) if str(value).strip() else None
                if subject:
                    meta = engine.meta_by_id.get(contract_id)
                    split_total = 0.0
                    for split_subject, split_amount in getattr(engine, "splits_by_contract", {}).get(contract_id, []) or []:
                        split_total += amount if split_subject == subject else parse_amount(split_amount)
                    contract_limit = meta.amount_override if meta is not None else None
                    if contract_limit is None:
                        try:
                            aggs = engine.aggregate(getattr(self._lark_pro_split_engine, "all_rows", {}))
                            match = next((a for a in aggs if a.contract_id == contract_id), None)
                            contract_limit = match.primary_change_amount if match is not None else None
                        except Exception:
                            contract_limit = None
                    if contract_limit is not None and split_total > float(contract_limit) + 0.01:
                        QMessageBox.warning(
                            self,
                            "合同金额拆分",
                            f"合同金额拆分合计 {split_total:,.2f} 不能大于主合同/变更合同金额 {float(contract_limit):,.2f}。",
                        )
                        return
                    engine.set_split(contract_id, subject, amount)
        except Exception as e:
            print(f"_v2_save_contract_split_row warning: {e}")

    def _v2_insert_contract_split_row(self, row_id: str) -> None:
        try:
            engine = getattr(self, "_lark_pro_contract_engine", None)
            if engine is None:
                return
            meta = None
            if str(row_id or "").startswith("contractsplit-"):
                rest = str(row_id).replace("contractsplit-", "", 1)
                contract_id, _idx = rest.rsplit("-", 1)
                meta = engine.meta_by_id.get(contract_id)
            elif str(row_id or "").startswith("contract-"):
                contract_name = str(row_id).replace("contract-", "", 1)
                meta = next(
                    (m for m in getattr(engine, "meta_by_id", {}).values() if m.name == contract_name),
                    None,
                )
            else:
                record_id = self._v2_row_id_to_record_id(row_id)
                meta = self._v2_contract_meta_for_row(record_id, row_id=row_id)
            if meta is None:
                QMessageBox.information(self, "合同拆分行", "请先在此行填写或选择合同名称。")
                return
            existing = {s for s, _ in getattr(engine, "splits_by_contract", {}).get(meta.contract_id, []) or []}
            idx = len(existing) + 1
            subject = f"未填写科目{idx}"
            while subject in existing:
                idx += 1
                subject = f"未填写科目{idx}"
            engine.set_split(meta.contract_id, subject, None)
            self._v2_mark_db_dirty(refresh_inputs=False, contracts=True)
            self._v2_refresh_grid()
        except Exception as e:
            print(f"_v2_insert_contract_split_row warning: {e}")

    def _v2_save_contract_flags(self, record_id, col_key, value, row_id=None):
        try:
            engine = getattr(self, "_lark_pro_contract_engine", None)
            meta = self._v2_contract_meta_for_row(record_id, row_id=row_id)
            if engine is None or meta is None:
                return
            if col_key == "contract_kind":
                engine.set_kind(meta.contract_id, clean_text(value) or "主合同")
            elif col_key == "contract_standalone":
                engine.set_standalone(meta.contract_id, clean_text(value) == "是")
        except Exception as e:
            print(f"_v2_save_contract_flags warning: {e}")

    def _v2_row_id_to_record_id(self, row_id):
        """Map a SplitRow row_id (e.g. "42-L1", "42-L2-0", "cc-…", "contract-…")
        to the underlying record_id, or -1 if it's a group header row.
        """
        try:
            if not row_id:
                return -1
            if row_id.startswith("cc-") or row_id.startswith("contract-"):
                return -1
            head = row_id.split("-", 1)[0]
            return int(head)
        except (ValueError, AttributeError):
            return -1

    def _record_by_id(self, record_id):
        if record_id < 0 or record_id >= len(self._lark_pro_records):
            return None
        rec = self._lark_pro_records[record_id]
        if rec.record_id != record_id:
            # records are kept in record_id order, but fall back to a scan
            for r in self._lark_pro_records:
                if r.record_id == record_id:
                    return r
            return None
        return rec

    def _mirror_record_to_legacy(self, rec):
        """After an in-memory edit, refresh the matching legacy dict in
        ``self.all_records`` / ``self.filtered_records`` so downloads, the old
        QTableView, etc. reflect the user edit immediately.
        """
        try:
            new_legacy = self._record_to_legacy_dict(rec)
            for i, leg in enumerate(self.all_records):
                if leg.get("record_id") == rec.record_id:
                    self.all_records[i].update(new_legacy)
                    break
            for i, leg in enumerate(self.filtered_records):
                if leg.get("record_id") == rec.record_id:
                    self.filtered_records[i].update(new_legacy)
                    break
            # Refresh the visible legacy model row.
            if hasattr(self, "table_model"):
                self.table_model.layoutChanged.emit()
        except Exception as e:
            print(f"_mirror_record_to_legacy error: {e}")

    def _v2_on_row_clicked(self, row_id, col_key):
        return

    def _v2_on_row_double_clicked(self, row_id, col_key):
        """Placeholder double-click handler (Batch B will wire this up
        properly through the toolbar + context-menu dispatch)."""
        if str(row_id or "").startswith("summary-"):
            if col_key == "summary_project_name":
                self._v2_open_cost_summary_project(row_id)
            elif col_key == "summary_mapped_projects":
                self._v2_open_mapping_editor(row_id)
            return
        rec_id = self._v2_row_id_to_record_id(row_id)
        if rec_id < 0:
            return
        rec = self._record_by_id(rec_id)
        if rec is None:
            return
        # The "attachment" column opens the URL — a small but useful early win
        # so the new grid behaves like the legacy one in this respect.
        if col_key in {"attachment", "request_no"} and rec.has_url:
            try:
                webbrowser.open(rec.link)
            except Exception as e:
                print(f"open url failed: {e}")

    def _v2_grid_row_by_id(self, row_id):
        try:
            model = self._v2_dyn_grid.grid_model() if self._v2_dyn_grid is not None else None
            if model is None:
                return None
            return next((r for r in model.rows() if r.row_id == row_id), None)
        except Exception:
            return None

    def _v2_open_cost_summary_project(self, row_id: str) -> None:
        """双击成本汇总某行 → 严格按照该 bucket 的 record_ids 钻取展示。

        新语义 (用户最新需求): 跳转后展示的数据 = 该 summary 行映射的所有
        record_id 集合所对应的 record, 不再走"按项目名字符串模糊匹配"。
        这样既能保证子集严格正确, 也能让"映射项目"编辑后的结果立刻在钻取
        时生效。
        """
        row = self._v2_grid_row_by_id(row_id)
        if row is None:
            return
        filter_names = list(row.raw_cells.get("filter_names") or row.raw_cells.get("raw_tokens") or [])
        record_ids = set(row.raw_cells.get("record_ids") or [])
        if not record_ids and not filter_names:
            return
        try:
            from lark_pro.views.grid_columns import ViewMode
            self._v2_project_drilldown_key = ""
            self._v2_summary_drilldown_active = True
            self._v2_summary_drilldown_record_ids = set(record_ids)
            self._v2_summary_drilldown_label = str(
                row.cells.get("summary_project_name") or row.raw_cells.get("project_name") or ""
            )
            self._v2_suppress_project_default_view = True
            self._v2_filtered_ids = None
            self._v2_base_grid_rows = []
            self._v2_last_project_filter_signature = None
            # 仍设置 project_filter 以便页面顶部显示当前钻取的项目名称; 真正
            # 的过滤靠 record_ids。
            if self._v2_project_filter is not None and filter_names:
                self._v2_project_filter.set_confirmed_names(
                    filter_names, emit=False,
                    group_label=self._v2_summary_drilldown_label or "成本汇总钻取",
                )
            self._v2_on_view_mode_changed(ViewMode.COST_CODE)
            try:
                self._v2_apply_filters()
                QApplication.processEvents()
            finally:
                self._v2_suppress_project_default_view = False
        except Exception as e:
            print(f"_v2_open_cost_summary_project warning: {e}")

    # ---- 成本汇总「映射项目」token 级别 override -----------------------------
    def _v2_get_cost_summary_token_overrides(self) -> dict:
        """读取 token → 目标 bucket project_key 的映射 override。

        持久化在 AutoCacheService 的 user_prefs 里, key = ``cost_summary_token_overrides``。
        值为空字符串表示"排除该 token";否则为 project_key (Project ID 或
        ``raw:xxx``)。
        """
        try:
            cache = getattr(self, "_lark_pro_cache", None)
            if cache is None:
                return {}
            data = cache.get_user_pref("cost_summary_token_overrides", {})
            if isinstance(data, dict):
                return {str(k).strip().casefold(): str(v or "") for k, v in data.items() if str(k).strip()}
        except Exception as e:
            print(f"_v2_get_cost_summary_token_overrides warning: {e}")
        return {}

    def _v2_set_cost_summary_token_overrides(self, mapping: dict) -> None:
        try:
            cache = getattr(self, "_lark_pro_cache", None)
            if cache is None:
                return
            cleaned = {str(k).strip().casefold(): str(v or "")
                       for k, v in (mapping or {}).items() if str(k).strip()}
            cache.set_user_pref("cost_summary_token_overrides", cleaned)
        except Exception as e:
            print(f"_v2_set_cost_summary_token_overrides warning: {e}")

    def _v2_open_mapping_editor(self, row_id: str) -> None:
        """成本汇总「映射项目」列双击 → 弹窗编辑该 bucket 的 token 映射。

        允许用户:
          - 从当前 bucket 移除一个 token (它会被路由回 resolver 默认结果,
            或在"排除"勾选时彻底从所有 bucket 中去掉)
          - 把别的 bucket 里的 token 重路由到当前 bucket
        保存后立刻刷新 grid。
        """
        from PyQt6.QtWidgets import (
            QDialog, QVBoxLayout, QHBoxLayout, QLabel, QListWidget,
            QListWidgetItem, QPushButton, QLineEdit,
        )
        row = self._v2_grid_row_by_id(row_id)
        if row is None:
            return
        target_key = str(row.raw_cells.get("project_key") or row.raw_cells.get("project_id") or "")
        if not target_key:
            return
        target_name = str(
            row.cells.get("summary_project_name") or row.raw_cells.get("project_name") or target_key
        )
        # 收集所有 summary 行的 token + 对应当前 bucket project_key (用于 UI 候选区)
        model = self._v2_dyn_grid.grid_model() if self._v2_dyn_grid is not None else None
        all_rows = list(model.rows()) if model is not None else []
        token_to_bucket: dict = {}  # token_casefold -> (display_token, current_bucket_key, bucket_label)
        own_tokens: list = []
        for r in all_rows:
            if not str(r.row_id or "").startswith("summary-"):
                continue
            bucket_key = str(r.raw_cells.get("project_key") or r.raw_cells.get("project_id") or "")
            bucket_label = str(r.cells.get("summary_project_name") or r.raw_cells.get("project_name") or bucket_key)
            tokens = list(r.raw_cells.get("filter_names") or r.raw_cells.get("raw_tokens") or [])
            for t in tokens:
                if not t:
                    continue
                key = str(t).strip().casefold()
                if key not in token_to_bucket:
                    token_to_bucket[key] = (str(t).strip(), bucket_key, bucket_label)
                if bucket_key == target_key:
                    own_tokens.append((str(t).strip(), key))
        overrides = dict(self._v2_get_cost_summary_token_overrides())
        # 弹窗本体
        dlg = QDialog(self)
        dlg.setWindowTitle(f"编辑项目「{target_name}」的映射 token")
        dlg.resize(640, 500)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(
            f"当前项目 [{target_name}] 包含 {len(own_tokens)} 个 token。\n"
            "勾选 = 属于本项目；取消勾选 = 从本项目剔除（保持原解析或排除）。\n"
            "下方『候选』区里勾选别项目的 token, 表示把它强制重路由到本项目。",
        ))
        search = QLineEdit(dlg)
        search.setPlaceholderText("搜索 token (支持中英文片段)…")
        v.addWidget(search)
        # 上半: 本 bucket 的 token (默认勾选)
        v.addWidget(QLabel("本项目当前包含的 token (取消勾选 = 从本项目剔除):"))
        own_list = QListWidget(dlg)
        for tok, key in sorted(set(own_tokens), key=lambda x: x[0].casefold()):
            it = QListWidgetItem(tok)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            override = overrides.get(key)
            checked = override is None or override == target_key
            it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, key)
            own_list.addItem(it)
        v.addWidget(own_list, 2)
        # 下半: 其他 bucket 的 token (默认不勾选)
        v.addWidget(QLabel("其他项目的 token (勾选 = 重路由到本项目):"))
        other_list = QListWidget(dlg)
        own_keys = {k for _, k in own_tokens}
        other_tokens = [(t, k, label) for k, (t, bk, label) in token_to_bucket.items()
                        if k not in own_keys and bk != target_key]
        for tok, key, label in sorted(other_tokens, key=lambda x: x[0].casefold()):
            it = QListWidgetItem(f"{tok}   ←  当前在: {label}")
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            override = overrides.get(key)
            checked = override == target_key
            it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, key)
            other_list.addItem(it)
        v.addWidget(other_list, 3)

        def _do_search(q: str):
            q = (q or "").strip().casefold()
            for lst in (own_list, other_list):
                for i in range(lst.count()):
                    item = lst.item(i)
                    text = item.text().casefold()
                    item.setHidden(bool(q) and q not in text)

        search.textChanged.connect(_do_search)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("取消", dlg)
        btn_save = QPushButton("应用并刷新", dlg)
        btn_save.setStyleSheet("font-weight: bold;")
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        v.addLayout(btn_row)
        btn_cancel.clicked.connect(dlg.reject)

        def _on_save():
            new_overrides = dict(overrides)
            # 处理本 bucket 取消勾选的 token (移除 / 排除)
            for i in range(own_list.count()):
                it = own_list.item(i)
                key = it.data(Qt.ItemDataRole.UserRole)
                if it.checkState() == Qt.CheckState.Checked:
                    if new_overrides.get(key) == target_key:
                        # 还原成 resolver 默认 → 删除 override
                        del new_overrides[key]
                else:
                    # 用户主动剔除 → 排除该 token (用空字符串值)
                    new_overrides[key] = ""
            # 处理其他 bucket 勾选的 token (重路由)
            for i in range(other_list.count()):
                it = other_list.item(i)
                key = it.data(Qt.ItemDataRole.UserRole)
                if it.checkState() == Qt.CheckState.Checked:
                    new_overrides[key] = target_key
                else:
                    # 之前重路由过来现在取消 → 还原成默认
                    if new_overrides.get(key) == target_key:
                        del new_overrides[key]
            self._v2_set_cost_summary_token_overrides(new_overrides)
            # 失效缓存 + 刷新
            self._v2_cost_summary_cache = None
            try:
                self._v2_refresh_grid()
            except Exception as e:
                print(f"refresh after mapping edit failed: {e}")
            dlg.accept()

        btn_save.clicked.connect(_on_save)
        dlg.exec()

    def _v2_adjust_project_mapping(self, row_id: str) -> None:
        row = self._v2_grid_row_by_id(row_id)
        if row is None:
            return
        raw_tokens = list(row.raw_cells.get("raw_tokens") or [])
        raw_token = raw_tokens[0] if raw_tokens else row.cells.get("summary_project_name", "")
        options = []
        if self._lark_pro_projects is not None:
            options = [p.display for p in self._lark_pro_projects.parent_projects()]
        if not options:
            QMessageBox.information(self, "项目映射", "Project 表暂无可选项目。")
            return
        choice, ok = QInputDialog.getItem(
            self,
            "调整项目映射",
            f"将原始项目名「{raw_token}」映射到：",
            options,
            0,
            False,
        )
        if not ok or not choice:
            return
        project_id = choice.split()[0].strip()
        if not project_id:
            return
        self._v2_save_project_alias(raw_token, project_id)
        self._v2_refresh_grid()

    def _v2_grid_context_stub(self, row_id, col_key, global_pos):
        """Phase 11 — full right-click menu for the v2 grid.

        Sections (top → bottom):
          复制 / 粘贴 / 翻译 当前单元格
          ─────────────────
          显示科目详细解释 (if col_key looks like cost code)
          AI 分析此行 (per-row stub for Phase 18)
          ─────────────────
          下载此行 / 打开链接 / 打开文件夹
          ─────────────────
          插入二级行 / 插入三级行 / 删除此行 (split context)
          批量替换…
        """
        menu = QMenu(self)
        rec_id = self._v2_row_id_to_record_id(row_id)

        if str(row_id or "").startswith("summary-"):
            act_open_summary = menu.addAction("跳转到该项目科目明细")
            act_open_summary.triggered.connect(lambda: self._v2_open_cost_summary_project(row_id))
            act_map_summary = menu.addAction("调整项目映射…")
            act_map_summary.triggered.connect(lambda: self._v2_adjust_project_mapping(row_id))
            menu.addSeparator()

        # --- Clipboard / translate ---
        if self._v2_dyn_grid is not None:
            act_copy = menu.addAction("复制单元格 (Ctrl+C)")
            act_copy.triggered.connect(self._v2_dyn_grid.copy_selection)
            act_paste = menu.addAction("粘贴 (Ctrl+V)")
            act_paste.triggered.connect(self._v2_dyn_grid.paste_clipboard)
            act_hide_cols = menu.addAction("隐藏所选列")
            act_hide_cols.triggered.connect(lambda: self._v2_hide_selected_columns(col_key))
        act_translate = menu.addAction("翻译所选单元格")
        act_translate.triggered.connect(
            lambda: self._v2_on_toolbar_action("translate.cell", {})
        )
        menu.addSeparator()

        # --- Cost code explanation ---
        if self._lark_pro_cost_codes is not None:
            act_explain = menu.addAction("显示科目详细解释")
            act_explain.triggered.connect(
                lambda: self._v2_show_cost_code_explanation(row_id, col_key)
            )

        # --- AI per-row stub ---
        act_ai = menu.addAction("AI 分析此行…")
        act_ai.triggered.connect(lambda: self._v2_prepare_ai_analysis(row_id=row_id))
        menu.addSeparator()

        # --- Download / link / folder ---
        if rec_id >= 0:
            act_open = menu.addAction("打开此行链接")
            act_open.triggered.connect(
                lambda: self._v2_on_row_double_clicked(row_id, "attachment")
            )
            act_dl = menu.addAction("下载此行附件")
            act_dl.triggered.connect(lambda: self._v2_download_single_row(rec_id))
            act_folder = menu.addAction("打开下载文件夹")
            act_folder.triggered.connect(lambda: self._v2_open_row_folder(rec_id))
        menu.addSeparator()

        # --- Split tree mutations ---
        eng = getattr(self, "_lark_pro_split_engine", None)
        if col_key in {"contract_name", "contract_amount", "contract_split_subject", "contract_split_amount", "contract_kind"}:
            act_contract_split = menu.addAction("插入合同拆分行")
            act_contract_split.triggered.connect(lambda: self._v2_insert_contract_split_row(row_id))
        if eng is not None and row_id in eng.all_rows:
            sr = eng.all_rows[row_id]
            if sr.level in (2, 3) and sr.parent_row_id and sr.parent_row_id in eng.all_rows:
                act_parent = menu.addAction("打开上级完整行")
                act_parent.triggered.connect(lambda: self._v2_show_parent_row_content(row_id))
            if sr.level in (0, 1, 2):
                act_ins = menu.addAction("插入拆分行")
                act_ins.triggered.connect(lambda: self._v2_insert_split_child(row_id))
            if sr.level in (2, 3):
                act_del = menu.addAction("删除此拆分行")
                act_del.triggered.connect(lambda: self._v2_delete_split_row(row_id))
        menu.addSeparator()

        act_batch = menu.addAction("批量替换…")
        act_batch.triggered.connect(lambda: self._v2_open_batch_replace(col_key))

        menu.exec(global_pos)

    def _v2_hide_selected_columns(self, fallback_col_key: str) -> None:
        if self._v2_dyn_grid is None:
            return
        try:
            model = self._v2_dyn_grid.grid_model()
            selected = self._v2_dyn_grid.selectionModel().selectedIndexes()
            keys = {
                model.columns()[ix.column()].key
                for ix in selected
                if ix.isValid() and 0 <= ix.column() < len(model.columns())
            }
            if not keys and fallback_col_key:
                keys = {fallback_col_key}
            if not keys:
                return
            self._v2_hidden_keys.update(keys)
            self._v2_refresh_grid()
            self._v2_persist_hidden_keys()
        except Exception as e:
            print(f"_v2_hide_selected_columns warning: {e}")

    def _v2_download_single_row(self, record_id: int) -> None:
        """Right-click "下载此行附件" — delegate to the legacy single-row downloader."""
        if record_id < 0 or record_id >= len(self.all_records):
            return
        try:
            self.download_single_record(record_id, self.all_records[record_id])
        except Exception as e:
            QMessageBox.warning(self, "下载", f"无法启动下载:\n{e}")

    def _v2_open_row_folder(self, record_id: int) -> None:
        """Right-click "打开下载文件夹" — opens the per-task download dir if exists."""
        if record_id < 0 or record_id >= len(self.all_records):
            return
        rec = self.all_records[record_id].copy()
        try:
            # Reuse the same builder the downloader uses so the path matches.
            from os.path import isdir
            import subprocess
            if not self.save_dir:
                QMessageBox.information(self, "打开文件夹", "请先选择文件保存主目录。")
                return
            rec["save_mode"] = self.cmb_save_mode.currentData()
            folder = build_task_dir(self.save_dir, rec)
            if folder and isdir(folder):
                if os.name == "nt":
                    os.startfile(folder)
                else:
                    subprocess.Popen(["xdg-open", folder])
            else:
                QMessageBox.information(self, "打开文件夹", "下载文件夹不存在或尚未下载。")
        except Exception as e:
            QMessageBox.warning(self, "打开文件夹", f"无法打开:\n{e}")

    def _v2_insert_split_child(self, parent_row_id: str) -> None:
        eng = getattr(self, "_lark_pro_split_engine", None)
        if eng is None:
            return
        new_row = eng.insert_child(parent_row_id)
        if new_row is None:
            QMessageBox.information(self, "\u63d2\u5165\u62c6\u5206\u884c", "\u65e0\u6cd5\u7ee7\u7eed\u63d2\u5165\uff08\u5df2\u8fbe\u5230\u4e09\u7ea7\u884c\u4e0a\u9650\uff09\u3002")
            return
        self._v2_persist_split_records([new_row.record_id])
        self._v2_log_adjustment(
            record_id=new_row.record_id,
            row_id=parent_row_id,
            column_key=f"insert_split:{new_row.row_id}",
            original_value="",
            old_value="",
            new_value=new_row.row_id,
            action="insert_split",
        )
        self._v2_refresh_grid()

    def _v2_delete_split_row(self, row_id: str) -> None:
        eng = getattr(self, "_lark_pro_split_engine", None)
        if eng is None:
            return
        row = eng.all_rows.get(row_id)
        parent_row_id = getattr(row, "parent_row_id", "") if row is not None else ""
        record_id = self._v2_row_id_to_record_id(row_id)
        reply = QMessageBox.question(
            self, "\u5220\u9664\u62c6\u5206\u884c",
            "\u786e\u5b9a\u5220\u9664\u6b64\u62c6\u5206\u884c\uff08\u53ca\u5176\u6240\u6709\u5b50\u884c\uff09\uff1f",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        warnings = eng.delete_row(row_id)
        for w in warnings:
            QMessageBox.warning(self, "\u5220\u9664\u62c6\u5206\u884c", w)
        self._v2_persist_split_records([record_id])
        if parent_row_id:
            self._v2_log_adjustment(
                record_id=record_id,
                row_id=parent_row_id,
                column_key=f"insert_split:{row_id}",
                original_value="",
                old_value=row_id,
                new_value="",
                action="insert_split",
            )
        self._v2_refresh_grid()

    def _v2_open_batch_replace(self, col_key: str) -> None:
        """Phase 3.5 — minimal batch-replace dialog scoped to one column."""
        from PyQt6.QtWidgets import QInputDialog
        if self._v2_dyn_grid is None:
            return
        old, ok = QInputDialog.getText(self, "批量替换", f"在「{col_key}」列中查找：")
        if not ok or not old:
            return
        new, ok = QInputDialog.getText(self, "批量替换", "替换为：")
        if not ok:
            return
        model = self._v2_dyn_grid.grid_model()
        rows = model.rows()
        cols = model.columns()
        try:
            col_idx = next(i for i, c in enumerate(cols) if c.key == col_key)
        except StopIteration:
            return
        if not cols[col_idx].editable:
            QMessageBox.information(self, "批量替换", "该列不可编辑，无法替换。")
            return
        n_replaced = 0
        for r_idx, row in enumerate(rows):
            cell = row.cells.get(col_key, "")
            if old not in cell:
                continue
            new_value = cell.replace(old, new)
            ix = model.index(r_idx, col_idx)
            try:
                model.setData(ix, new_value, Qt.ItemDataRole.EditRole)
                n_replaced += 1
            except Exception as e:
                print(f"batch replace setData failed at row {r_idx}: {e}")
        QMessageBox.information(
            self, "批量替换", f"已替换 {n_replaced} 个单元格。",
        )

    def _v2_show_cost_code_explanation(self, row_id, col_key):
        """Popup the English + Chinese explanation for the cell's cost code."""
        if self._v2_dyn_grid is None or self._lark_pro_cost_codes is None:
            return
        try:
            model = self._v2_dyn_grid.grid_model()
            rows = model.rows()
            for r in rows:
                if r.row_id == row_id:
                    code = r.cells.get(col_key) or r.cells.get("sw_cost_code") or r.cells.get("cc_code")
                    if not code:
                        return
                    en, zh = self._lark_pro_cost_codes.explain(code)
                    if not en and not zh:
                        QMessageBox.information(self, "科目解释", f"未找到 Cost Code「{code}」对应的释义。")
                        return
                    QMessageBox.information(self, f"科目解释 — {code}", f"English:\n{en}\n\n中文:\n{zh}")
                    return
        except Exception as e:
            print(f"_v2_show_cost_code_explanation error: {e}")

    def _v2_show_parent_row_content(self, row_id: str) -> None:
        """打开独立窗口，用 Grid 展示上级行的完整一行内容。

        采用当前视角的列结构和列隐藏状态，提供“显示全部列”切换以便
        临时查看在当前视角被隐藏的列。
        """
        eng = getattr(self, "_lark_pro_split_engine", None)
        if eng is None or row_id not in eng.all_rows:
            return
        sr = eng.all_rows[row_id]
        parent_id = getattr(sr, "parent_row_id", None)
        parent = eng.all_rows.get(parent_id) if parent_id else None
        if parent is None:
            QMessageBox.information(self, "上级行内容", "当前行没有可展示的上级行。")
            return
        rec = self._record_by_id(parent.record_id)
        if rec is None:
            QMessageBox.information(self, "上级行内容", "未找到上级行对应的流程数据。")
            return
        cost_codes = getattr(self, "_lark_pro_cost_codes", None)
        if cost_codes is None:
            QMessageBox.information(self, "上级行内容", "成本科目索引尚未加载，无法展示。")
            return

        # 隐藏该 record 下除目标父行以外的其它行
        sibling_ids = {
            r.row_id for r in eng.rows_by_record.get(parent.record_id, [])
            if r.row_id != parent.row_id
        }

        dlg = QDialog(self)
        dlg.setWindowTitle(f"上级行完整内容 — {clean_text(parent.project_name) or parent.row_id}")
        dlg.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        dlg.resize(1400, 220)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(4)

        hint = QLabel(
            f"上级行：{parent.level_label} / {clean_text(parent.project_name)} / "
            f"{clean_text(parent.cost_code) or '(无 Cost Code)'}"
        )
        hint.setStyleSheet("color:#5f6368;background:#f1f3f4;border-radius:4px;padding:4px 8px;")
        layout.addWidget(hint)

        from lark_pro.views.grid import Grid
        from lark_pro.views.presenter import build_rows

        grid = Grid(dropdown_provider=self._dropdown_options, parent=dlg)
        dlg.grid = grid

        state = {"show_all_columns": False}

        def render():
            hidden = set() if state["show_all_columns"] else set(self._v2_hidden_keys or set())
            try:
                rows = build_rows(
                    [rec],
                    eng,
                    cost_codes,
                    view_mode=self._v2_view_mode,
                    contracts_by_row=self._v2_build_contracts_by_row(eng),
                    budgets=self._v2_load_budgets(),
                    external_costs=self._v2_load_external_costs(),
                    download_status=getattr(self, "_v2_download_status_by_record", {}),
                    hide_split_row_ids=sibling_ids,
                    flow_group_by_cost_code=self._v2_flow_group_by_cost_code,
                    user_modified_cells=self._v2_user_modified_cells(),
                    adjustment_logs=self._v2_adjustment_logs(),
                    analysis_overrides=self._v2_analysis_overrides(),
                    metric_mode=getattr(self, "_v2_metric_mode", "unit_price"),
                    project_resolver=self._v2_project_resolver(),
                    vendor_resolver=self._v2_vendor_resolver(),
                )
            except Exception as e:
                print(f"_v2_show_parent_row_content build_rows error: {e}")
                rows = []
            # 仅保留与父行同一 row_id 的行（过滤掉视角内的分组/汇总行）
            rows = [r for r in rows if getattr(r, "row_id", "") == parent.row_id]
            grid.set_view_mode(self._v2_view_mode, hidden_keys=hidden)
            grid.set_rows(rows)

        tools = QHBoxLayout()
        btn_toggle = QPushButton("显示全部列", dlg)
        btn_toggle.setCheckable(True)

        def on_toggle(checked: bool):
            state["show_all_columns"] = bool(checked)
            btn_toggle.setText("仅显示当前视角列" if checked else "显示全部列")
            render()

        btn_toggle.toggled.connect(on_toggle)
        tools.addWidget(btn_toggle)
        tools.addStretch()
        layout.addLayout(tools)

        layout.addWidget(grid, 1)
        render()

        try:
            grid.contextRequest.connect(self._v2_grid_context_stub)
        except Exception:
            pass
        try:
            grid.rowDoubleClicked.connect(self._v2_on_row_double_clicked)
        except Exception:
            pass

        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        if not hasattr(self, "_v2_parent_row_dialogs"):
            self._v2_parent_row_dialogs = []
        self._v2_parent_row_dialogs.append(dlg)
        dlg.finished.connect(
            lambda _=None, d=dlg: self._v2_parent_row_dialogs.remove(d)
            if d in self._v2_parent_row_dialogs else None
        )

    # 项目1: 门牌号筛选已删除，refresh_door_filter_options 改为 no-op。
    def refresh_door_filter_options(self):
        return

    def selected_sources(self):
        return set(self.cmb_source_filter.checked_data())

    def selected_statuses(self):
        return set(self.cmb_status_filter.checked_data())

    def selected_combo_fields(self):
        return []

    # 项目3: 旧组合筛选清理逻辑改为重置 v2 ComboFilterPanel。
    def clear_combo_filter(self):
        self.resetting_filters = True
        try:
            if getattr(self, "_v2_combo_panel", None) is not None:
                self._v2_combo_panel.clear()
        finally:
            self.resetting_filters = False
        self.apply_filters_from_user()

    # 项目1: 项目筛选变化时只走重置 + 重新筛选，不再触碰已删除的门牌号控件。
    def on_project_filter_changed(self):
        if self.resetting_filters:
            return
        self.reset_dependent_filters()
        self.apply_filters_from_user()

    def reset_dependent_filters(self):
        self.resetting_filters = True
        try:
            self.save_dir = ""
            if hasattr(self, "lbl_dir_status"):
                self.lbl_dir_status.setText("尚未选择保存路径")
                self.lbl_dir_status.setStyleSheet("color: #d93025; font-weight: bold;")
            self.column_filters = {}
            self.refresh_header_filter_styles()
        finally:
            self.resetting_filters = False

    def apply_filters_from_user(self):
        if self.resetting_filters:
            return
        if self.download_active and not self.confirm_cancel_for_refilter():
            return
        if self.filter_timer:
            self.filter_timer.start()
        else:
            self.apply_filters()

    def _on_source_filter_pending(self):
        """勾选数据源/状态时只显示“有待确认改动”，不立即重新筛选。"""
        if self.resetting_filters:
            return
        lbl = getattr(self, "lbl_source_filter_pending", None)
        if lbl is not None:
            lbl.setText("有待确认的筛选改动，点击右侧『确认筛选』后生效。")

    def _on_source_filter_confirmed(self):
        """点击数据源/状态的『确认筛选』后真正应用筛选。"""
        lbl = getattr(self, "lbl_source_filter_pending", None)
        if lbl is not None:
            lbl.setText("")
        self.apply_filters_from_user()

    def apply_filters(self):
        start = time.perf_counter()
        context = self.current_filter_context()
        filtered = []
        for record in self.all_records:
            if not self.accepts_primary_filters(record, context):
                continue
            if not self.accepts_column_filters(record):
                continue
            filtered.append(record)
        if USE_NEW_GRID and self._v2_dyn_grid is not None:
            self.filtered_records = filtered
            self.update_data_stats()
            self.update_selection_stats()
            self.check_ready()
            self._v2_perf("legacy_filter.primary_only", start, records=len(filtered))
            if not getattr(self, "_v2_in_apply", False):
                self._v2_in_apply = True
                try:
                    self._v2_apply_filters()
                finally:
                    self._v2_in_apply = False
            return
        if self.group_by_cost_code:
            filtered.sort(key=lambda item: (clean_text(item.get("cost_code", "")).casefold(), clean_text(item.get("process_id", ""))))
            display_records = self.records_with_cost_subtotals(filtered)
        else:
            self.apply_sort_columns(filtered)
            display_records = filtered
        self.filtered_records = filtered
        self.table_model.set_records(display_records)
        self.refresh_table_row_heights()
        self.update_selected_doors_label()
        self.update_data_stats()
        self.update_selection_stats()
        self.check_ready()
        # Batch A4: re-run the v2 filter chain so the new grid stays in sync
        # with every legacy filter change. Guard so we don't loop during the
        # initial _on_v2_loaded flow (which calls both explicitly).
        if USE_NEW_GRID and self._v2_dyn_grid is not None and not getattr(self, "_v2_in_apply", False):
            self._v2_in_apply = True
            try:
                self._v2_apply_filters()
            finally:
                self._v2_in_apply = False
        self._v2_perf("legacy_filter.full", start, records=len(filtered))

    def records_with_cost_subtotals(self, records):
        display_records = []
        current_key = None
        group_records = []

        def flush_group():
            if not group_records:
                return
            display_records.extend(group_records)
            display_records.append(self.cost_subtotal_record(current_key, group_records))

        for record in records:
            key = clean_text(record.get("cost_code", "")) or "未填写成本代码"
            if current_key is None:
                current_key = key
            if key != current_key:
                flush_group()
                group_records = []
                current_key = key
            group_records.append(record)
        flush_group()
        return display_records

    def cost_subtotal_record(self, cost_code, records):
        total_count = len(records)
        lark_count = sum(1 for record in records if record.get("source_type") == "Lark")
        ramp_count = sum(1 for record in records if record.get("source_type") == "Ramp")
        total_amount = sum(record.get("amount_value", 0.0) for record in records)
        return {
            "_row_type": "cost_subtotal",
            "_tooltip": f"{cost_code} 小计：{total_count} 行，Lark {lark_count}，Ramp {ramp_count}，金额 {total_amount:,.2f}",
            "source_type": "小计",
            "display_type": "小计",
            "status_text": f"{cost_code} 小计",
            "process_id": f"{total_count} 行",
            "name": f"Lark {lark_count} / Ramp {ramp_count}",
            "door_numbers": "",
            "reason": "成本代码小计",
            "detail": f"数据行数 {total_count}；Lark {lark_count}；Ramp {ramp_count}",
            "cost_code": cost_code,
            "payer": "",
            "payee": "",
            "amount": f"{total_amount:,.2f}",
            "amount_value": total_amount,
            "attachment_display": "",
            "web_count_text": "",
            "actual_count_text": "",
            "validation_text": "",
            "progress_text": "",
            "task_status_text": "小计行，不参与下载",
            "link": "",
        }

    def sort_value_for_record(self, record, field):
        if field == "amount":
            return record.get("amount_value", 0.0)
        if field == "process_id":
            return (record.get("payment_date") or datetime.min.date(), clean_text(record.get(field, "")))
        return clean_text(record.get(field, "")).casefold()

    def apply_sort_columns(self, records):
        for field, order in reversed(self.sort_columns):
            records.sort(key=lambda record, f=field: self.sort_value_for_record(record, f), reverse=order == Qt.SortOrder.DescendingOrder)

    # 项目1+2+3+5: 已移除门牌号 / 旧组合筛选；新结构基于 6 类 display_type + 状态。
    def current_filter_context(self):
        return {
            "sources": self.selected_sources(),     # 选中的 6 类 display_type
            "statuses": self.selected_statuses(),   # 选中的状态（含 Ramp）
        }

    def accepts_primary_filters(self, record, context=None):
        context = context or self.current_filter_context()
        sources = context["sources"]
        statuses = context["statuses"]
        # 项目2: sources 现在比对 record["display_type"]（6 类细分），而不是 source_type。
        if sources:
            display_type = record.get("display_type", "")
            if display_type not in sources:
                return False
        # 状态过滤：Ramp 走 status_text="Ramp"，Lark 走 lark_status。
        if statuses:
            if record["source_type"] == "Lark":
                if record.get("lark_status", "") not in statuses:
                    return False
            else:
                # Ramp / 其他源 → 用 status_text 比对（默认 status_text="Ramp"）。
                if record.get("status_text", "") not in statuses:
                    return False
        # 项目5: 不再要求门牌号必选。已删除门牌号筛选硬约束。
        return True

    def record_matches_combo_condition(self, record, condition):
        if condition.get("date_mode") != "none" and not self.record_matches_date_condition(record, condition):
            return False
        fields = condition.get("fields") or []
        terms = condition.get("terms") or []
        if not terms or not fields:
            return True
        field_matches = []
        for field in fields:
            text = clean_text(record.get(field, ""))
            matches_terms = any(text_contains_term(text, term) for term in terms)
            if condition.get("match") == "exclude":
                matches_terms = not matches_terms
            field_matches.append(matches_terms)
        if condition.get("field_logic") == "all":
            return all(field_matches)
        return any(field_matches)

    def record_matches_date_condition(self, record, condition):
        payment_date = record.get("payment_date")
        if not payment_date:
            return False
        start = condition.get("date_from")
        end = condition.get("date_to")
        mode = condition.get("date_mode")
        if mode == "year":
            return payment_date.year == start.year
        if mode == "month":
            return payment_date.year == start.year and payment_date.month == start.month
        if mode == "day":
            return payment_date == start
        if mode == "range":
            if start and end and start > end:
                start, end = end, start
            return (start is None or payment_date >= start) and (end is None or payment_date <= end)
        return True

    def accepts_column_filters(self, record, skip_field=None):
        for field, payload in self.column_filters.items():
            if field == skip_field:
                continue
            if payload is None:
                continue
            if not isinstance(payload, dict):
                payload = {"allowed": payload, "include_terms": [], "exclude_terms": [], "date_mode": "none"}
            value = clean_text(record.get(field, ""))
            display = value or "(空白)"
            allowed = payload.get("allowed")
            if allowed is not None and display not in allowed:
                return False
            include_terms = payload.get("include_terms") or []
            exclude_terms = payload.get("exclude_terms") or []
            if include_terms and not any(text_contains_term(value, term) for term in include_terms):
                return False
            if exclude_terms and any(text_contains_term(value, term) for term in exclude_terms):
                return False
            if field == "process_id" and payload.get("date_mode") != "none":
                if not self.record_matches_date_condition(record, payload):
                    return False
        return True

    def header_filter_source_records(self, skip_field):
        context = self.current_filter_context()
        return [
            record for record in self.all_records
            if self.accepts_primary_filters(record, context) and self.accepts_column_filters(record, skip_field=skip_field)
        ]

    # 项目1: 门牌号筛选已删除，update_selected_doors_label 改为 no-op。
    def update_selected_doors_label(self):
        return

    def refresh_header_filter_styles(self):
        last_col = self.table_model.columnCount() - 1
        if last_col >= 0:
            self.table_model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, last_col)

    def _v2_update_grid_summary_bar(self, records=None, rows=None):
        if not hasattr(self, "_v2_grid_summary_bar") or self._v2_grid_summary_bar is None:
            return
        try:
            if rows is None and self._v2_dyn_grid is not None:
                rows = self._v2_dyn_grid.grid_model().rows()
            rows = list(rows or [])
            visible_rows = [
                r for r in rows
                if not getattr(r, "is_group", False) and getattr(r, "record_id", -1) >= 0
            ]
            record_ids = {r.record_id for r in visible_rows}
            records_by_id = {}
            if records is not None:
                records_by_id.update({r.record_id: r for r in records})
            for rid in record_ids:
                if rid not in records_by_id:
                    rec = self._record_by_id(rid)
                    if rec is not None:
                        records_by_id[rid] = rec

            lark_count = 0
            ramp_count = 0
            flow_total = 0.0
            for rec in records_by_id.values():
                if getattr(rec, "flow_type_group", "") == "Ramp" or getattr(rec, "display_flow_type", "") == "Ramp":
                    ramp_count += 1
                else:
                    lark_count += 1
                try:
                    flow_total += float(str(rec.get("amount") or 0.0).replace(",", ""))
                except (TypeError, ValueError):
                    pass

            split_total = 0.0
            seen_row_ids = set()
            payers = set()
            payees = set()
            visible_row_ids = {r.row_id for r in visible_rows}
            engine = getattr(self, "_lark_pro_split_engine", None)
            parent_row_ids = set()
            if engine is not None:
                for r in visible_rows:
                    sr = getattr(engine, "all_rows", {}).get(r.row_id)
                    parent_id = getattr(sr, "parent_row_id", None) if sr is not None else None
                    if parent_id in visible_row_ids:
                        parent_row_ids.add(parent_id)
            for r in visible_rows:
                if r.row_id in seen_row_ids:
                    continue
                seen_row_ids.add(r.row_id)
                payers.add(r.cells.get("payer", ""))
                payees.add(r.cells.get("payee", ""))
                if r.row_id in parent_row_ids:
                    continue
                try:
                    split_total += float(r.raw_cells.get("split_amount") or 0.0)
                except (TypeError, ValueError):
                    pass
            payers.discard("")
            payees.discard("")

            download_note = ""
            if getattr(self, "download_active", False):
                total = len(getattr(self, "active_tasks_by_row", {}) or {})
                status_values = list((getattr(self, "_v2_download_status_by_record", {}) or {}).values())
                success = sum(1 for st in status_values if "完成" in str(st.get("status", "")) or "✅" in str(st.get("status", "")))
                failed = sum(1 for st in status_values if "失败" in str(st.get("status", "")) or "❌" in str(st.get("status", "")))
                skipped = sum(1 for st in status_values if "跳过" in str(st.get("status", "")))
                done = min(total, success + failed + skipped)
                progress = f"{done}/{total}" if total else "0/0"
                download_note = (
                    f" | 本次下载 {progress} 成功{success} 失败{failed} 跳过{skipped}"
                )
            self._v2_grid_summary_bar.setText(
                f"当前展示：流程 {len(record_ids):,} | Lark {lark_count:,} / Ramp {ramp_count:,} | "
                f"付款人 {len(payers):,} 收款人 {len(payees):,} | "
                f"流程金额 {flow_total:,.2f} | 流程拆分金额 {split_total:,.2f}{download_note}"
            )
        except Exception as e:
            print(f"_v2_update_grid_summary_bar warning: {e}")

    def update_data_stats(self):
        if USE_NEW_GRID and self._v2_dyn_grid is not None:
            if hasattr(self, "lbl_summary"):
                self.lbl_summary.setVisible(False)
            self._v2_update_grid_summary_bar()
            return
        stats_records = list(self.filtered_records)
        if USE_NEW_GRID and self._v2_dyn_grid is not None:
            try:
                proj_state = self._v2_project_filter.state() if self._v2_project_filter else None
                if proj_state and not proj_state.is_empty() and self._v2_filtered_ids is not None:
                    ids = set(self._v2_filtered_ids)
                    stats_records = [
                        record for record in self.filtered_records
                        if record.get("record_id") in ids
                    ]
            except Exception:
                stats_records = list(self.filtered_records)
        total_lark = sum(1 for record in stats_records if record["source_type"] == "Lark")
        total_ramp = len(stats_records) - total_lark
        payers = {record.get("payer") for record in stats_records if record.get("payer")}
        payees = {record.get("payee") for record in stats_records if record.get("payee")}
        total_amount = sum(record.get("amount_value", 0.0) for record in stats_records)
        lark_amount = sum(record.get("amount_value", 0.0) for record in stats_records if record["source_type"] == "Lark")
        ramp_amount = sum(record.get("amount_value", 0.0) for record in stats_records if record["source_type"] == "Ramp")
        loaded_count = len(self.all_records) if hasattr(self, "all_records") else len(self.filtered_records)
        visible_count = len(self.filtered_records)
        proj_pending = False
        if USE_NEW_GRID and self._v2_dyn_grid is not None:
            proj_state = self._v2_project_filter.state() if self._v2_project_filter else None
            if proj_state and proj_state.is_empty():
                visible_count = 0
                proj_pending = True
            else:
                try:
                    grid_rows = self._v2_dyn_grid.grid_model().rows()
                    visible_count = max(0, len(grid_rows) - (1 if grid_rows and grid_rows[-1].row_id == "__totals__" else 0))
                except Exception:
                    visible_count = len(self._v2_filtered_ids or [])
        else:
            try:
                visible_count = self.table_model.rowCount()
            except Exception:
                visible_count = len(self.filtered_records)
        pending_note = " | 请先勾选项目" if proj_pending else ""
        self.lbl_summary.setText(
            f"已加载 {loaded_count:,} / 通过筛选 {len(stats_records):,} / 显示 {visible_count:,}{pending_note} | "
            f"(Lark {total_lark} / Ramp {total_ramp}) "
            f"付款人 {len(payers)} 收款人 {len(payees)} | "
            f"总金额 {total_amount:,.2f} (Lark {lark_amount:,.2f} / Ramp {ramp_amount:,.2f})"
        )

    def update_selection_stats(self):
        if not hasattr(self, "lbl_selection_stats"):
            return
        self.lbl_selection_stats.setText(self.selection_stats_text(self.table))

    def selection_stats_text(self, table):
        amount_col = next((idx for idx, (key, _) in enumerate(self.table_model.COLUMNS) if key == "amount"), -1)
        selected_amount_rows = set()
        for index in table.selectedIndexes():
            if index.column() == amount_col:
                selected_amount_rows.add(index.row())
        values = []
        for row in selected_amount_rows:
            record = self.record_at_model_row(row)
            if record:
                values.append(record.get("amount_value", 0.0))
        count = len(values)
        total = sum(values)
        average = total / count if count else 0.0
        minimum = min(values) if values else 0.0
        maximum = max(values) if values else 0.0
        return f"选区：金额数量{count} 合计{total:,.2f} 平均{average:,.2f} 最小{minimum:,.2f} 最大{maximum:,.2f}"

    def show_column_menu(self):
        menu = QMenu(self)
        for col, (_, label) in enumerate(self.table_model.COLUMNS):
            action = QAction(label, self, checkable=True)
            action.setChecked(not self.table.isColumnHidden(col))
            action.triggered.connect(lambda checked, c=col: self.table.setColumnHidden(c, not checked))
            menu.addAction(action)
        menu.exec(self.btn_columns.mapToGlobal(self.btn_columns.rect().bottomLeft()))

    def toggle_cost_grouping(self):
        self.group_by_cost_code = not self.group_by_cost_code
        self.btn_group_cost.setText("取消成本代码归类" if self.group_by_cost_code else "按成本代码归类展示")
        self.apply_filters()

    def record_at_model_row(self, row):
        if 0 <= row < len(self.table_model.records):
            record = self.table_model.records[row]
            if record.get("_row_type") == "cost_subtotal":
                return None
            return record
        return None

    def open_scope_excel(self):
        path = os.path.join(self.script_dir(), "Explanation of Scope 中英文.xlsx")
        if not os.path.exists(path):
            QMessageBox.warning(self, "未找到文件", f"脚本同目录下未找到：\n{path}")
            return
        os.startfile(path)

    def show_header_menu(self, section, table=None):
        table = table or self.table
        field = self.table_model.column_key(section)
        label = self.table_model.column_label(section)
        if field in {"attachment_display", "link_action", "folder_action"}:
            return
        menu = QMenu(self)
        action_asc = menu.addAction(f"{label} 升序排序（可多列）")
        action_desc = menu.addAction(f"{label} 降序排序（可多列）")
        action_clear_sort = menu.addAction("取消此列排序")
        action_clear_sort.setEnabled(any(item[0] == field for item in self.sort_columns))
        action_clear_all_sorts = menu.addAction("清除全部排序")
        action_clear_all_sorts.setEnabled(bool(self.sort_columns))
        menu.addSeparator()
        action_filter = menu.addAction(f"{label} 筛选...")
        action_clear = menu.addAction("清除此列筛选")
        action_clear.setEnabled(field in self.column_filters)
        header = table.horizontalHeader()
        global_pos = header.mapToGlobal(QPoint(header.sectionViewportPosition(section), header.height()))
        action = menu.exec(global_pos)
        if action == action_asc:
            self.sort_table_by_column(section, Qt.SortOrder.AscendingOrder)
        elif action == action_desc:
            self.sort_table_by_column(section, Qt.SortOrder.DescendingOrder)
        elif action == action_clear_sort:
            self.clear_sort_for_column(section)
        elif action == action_clear_all_sorts:
            self.clear_all_sorts()
        elif action == action_filter:
            self.show_header_filter_dialog(section)
        elif action == action_clear:
            self.column_filters.pop(field, None)
            self.refresh_header_filter_styles()
            self.apply_filters()

    def sort_table_by_column(self, section, order):
        field = self.table_model.column_key(section)
        self.sort_columns = [item for item in self.sort_columns if item[0] != field]
        self.sort_columns.append((field, order))
        self.apply_filters()
        self.refresh_sort_indicators()
        self.update_selection_stats()

    def clear_sort_for_column(self, section):
        field = self.table_model.column_key(section)
        self.sort_columns = [item for item in self.sort_columns if item[0] != field]
        self.apply_filters()
        self.refresh_sort_indicators()

    def clear_all_sorts(self):
        self.sort_columns = []
        self.apply_filters()
        self.refresh_sort_indicators()

    def refresh_sort_indicators(self):
        self.refresh_header_filter_styles()
        if not self.sort_columns:
            self.table.horizontalHeader().setSortIndicatorShown(False)
            if self.detached_table_window:
                self.detached_table_window.table.horizontalHeader().setSortIndicatorShown(False)
            return
        field, order = self.sort_columns[0]
        section = next((idx for idx, (key, _) in enumerate(self.table_model.COLUMNS) if key == field), 0)
        self.table.horizontalHeader().setSortIndicatorShown(True)
        self.table.horizontalHeader().setSortIndicator(section, order)
        if self.detached_table_window:
            self.detached_table_window.table.horizontalHeader().setSortIndicatorShown(True)
            self.detached_table_window.table.horizontalHeader().setSortIndicator(section, order)

    def show_header_filter_dialog(self, section):
        field = self.table_model.column_key(section)
        if field in {"attachment_display", "link_action", "folder_action"}:
            return
        source_records = self.header_filter_source_records(field)
        values = sorted({clean_text(record.get(field, "")) or "(空白)" for record in source_records}, key=str.lower)
        if not values:
            return
        current = self.column_filters.get(field)
        dialog = ColumnFilterDialog(f"{self.table_model.column_label(section)} 筛选", values, current, field, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected_values = dialog.selected_values()
        if not self.column_filter_is_active(selected_values, values):
            self.column_filters.pop(field, None)
        else:
            self.column_filters[field] = selected_values
        self.refresh_header_filter_styles()
        self.apply_filters()

    def column_filter_is_active(self, payload, values):
        allowed = payload.get("allowed")
        all_values_selected = allowed is None or len(allowed) == len(values)
        has_terms = bool(payload.get("include_terms") or payload.get("exclude_terms"))
        has_date = payload.get("date_mode") not in (None, "none")
        if all_values_selected:
            payload["allowed"] = None
        return (not all_values_selected) or has_terms or has_date

    def handle_table_double_click(self, index):
        if not index.isValid():
            return
        key = self.table_model.column_key(index.column())
        if key == "link_action":
            self.open_link(index.row())
        elif key == "folder_action":
            self.open_task_folder(index.row())

    def show_table_context_menu(self, pos, table=None):
        table = table or self.table
        index = table.indexAt(pos)
        if not index.isValid():
            return
        row = index.row()
        col = index.column()
        record = self.record_at_model_row(row)
        if not record:
            return
        key = self.table_model.column_key(col)
        display = clean_text(self.table_model.data(index, Qt.ItemDataRole.DisplayRole))
        menu = QMenu(self)
        action_copy = menu.addAction("复制此单元格")
        action_translate = menu.addAction("翻译所选单元格")
        menu.addSeparator()
        action_download = menu.addAction("下载此行附件到文件夹")
        action_open_link = menu.addAction("打开此行链接")
        action_open_folder = menu.addAction("打开此行文件夹")
        if not record.get("link"):
            action_open_link.setEnabled(False)
        action = menu.exec(table.viewport().mapToGlobal(pos))
        if action == action_copy:
            QApplication.clipboard().setText(display)
        elif action == action_translate:
            self.translate_selected_legacy_cells(table, fallback_index=index)
        elif action == action_download:
            self.download_single_record(row, record)
        elif action == action_open_link:
            self.open_link(row)
        elif action == action_open_folder:
            self.open_task_folder(row)

    def jump_to_cell(self, row, col=None):
        if isinstance(row, tuple) and row and row[0] == "v2":
            _, row_id, col_key = row
            self._v2_jump_to_cell(row_id, col_key)
            return
        if USE_NEW_GRID and self._v2_dyn_grid is not None and isinstance(row, str):
            self._v2_jump_to_cell(row, col)
            return
        index = self.table_model.index(row, col)
        self.table.setCurrentIndex(index)
        self.table.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)

    def _v2_jump_to_cell(self, row_id, col_key):
        if self._v2_dyn_grid is None:
            return
        model = self._v2_dyn_grid.grid_model()
        row_idx = model.row_for_id(row_id)
        if row_idx is None:
            return
        cols = model.columns()
        try:
            col_idx = next(i for i, c in enumerate(cols) if c.key == col_key)
        except StopIteration:
            col_idx = 0
        index = model.index(row_idx, col_idx)
        self._v2_dyn_grid.setCurrentIndex(index)
        self._v2_dyn_grid.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
        self._v2_dyn_grid.setFocus(Qt.FocusReason.OtherFocusReason)

    def show_search_dialog(self):
        if self.search_dialog is None:
            self.search_dialog = SearchDialog(self)
        self.search_dialog.show()
        self.search_dialog.raise_()
        self.search_dialog.activateWindow()

    def copy_selection(self):
        self.copy_selection_from_table(self.table)

    def copy_selection_from_table(self, table):
        indexes = table.selectedIndexes()
        if not indexes:
            return
        indexes = sorted(indexes, key=lambda idx: (idx.row(), idx.column()))
        rows = sorted({idx.row() for idx in indexes})
        cols = sorted({idx.column() for idx in indexes})
        selected = {(idx.row(), idx.column()): idx for idx in indexes}
        lines = []
        for row in rows:
            values = []
            for col in cols:
                idx = selected.get((row, col))
                values.append(clean_text(self.table_model.data(idx, Qt.ItemDataRole.DisplayRole)) if idx else "")
            lines.append("\t".join(values))
        QApplication.clipboard().setText("\n".join(lines))

    def export_data(self, mode):
        # Phase 15 — prefer the v2 grid as the export source when it's active.
        # That way the user gets exactly the columns/rows/formatted text shown
        # on screen (hidden columns excluded, splits respected, "$1,234.50"
        # style formatting preserved).
        if USE_NEW_GRID and self._v2_dyn_grid is not None:
            v2_rows = self._v2_grid_export_rows()
            if v2_rows:
                if mode == "excel":
                    path, _ = QFileDialog.getSaveFileName(
                        self, "导出 Excel (所见即所得)", self.script_dir(),
                        "Excel Files (*.xlsx)",
                    )
                    if not path:
                        return
                    pd.DataFrame(v2_rows).to_excel(path, index=False)
                else:
                    path, _ = QFileDialog.getSaveFileName(
                        self, "导出 CSV (所见即所得)", self.script_dir(),
                        "CSV Files (*.csv)",
                    )
                    if not path:
                        return
                    with open(path, "w", newline="", encoding="utf-8-sig") as f:
                        writer = csv.DictWriter(f, fieldnames=list(v2_rows[0].keys()))
                        writer.writeheader()
                        writer.writerows(v2_rows)
                QMessageBox.information(self, "导出完成", f"已导出：\n{path}")
                return

        # Legacy fallback (used when v2 grid is disabled or has no rows).
        if not self.filtered_records:
            QMessageBox.information(self, "导出", "当前没有可导出的数据。")
            return
        if mode == "excel":
            path, _ = QFileDialog.getSaveFileName(self, "导出 Excel", self.script_dir(), "Excel Files (*.xlsx)")
            if not path:
                return
            rows = self.export_rows()
            pd.DataFrame(rows).to_excel(path, index=False)
        else:
            path, _ = QFileDialog.getSaveFileName(self, "导出 CSV", self.script_dir(), "CSV Files (*.csv)")
            if not path:
                return
            rows = self.export_rows()
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)
        QMessageBox.information(self, "导出完成", f"已导出：\n{path}")

    def _v2_grid_export_rows(self):
        """Build dict-rows for a WYSIWYG export from the active v2 grid.

        Iterates the QAbstractTableModel using the same DisplayRole the UI
        sees, then skips:
          * hidden columns (queried from the grid's horizontalHeader)
          * hidden rows (queried via ``isRowHidden``)
        """
        grid = self._v2_dyn_grid
        if grid is None:
            return []
        model = grid.model()
        if model is None:
            return []
        if not hasattr(model, "columns"):
            return []

        cols = model.columns()
        # Hidden-column preferences are already applied by GridModel.columns().
        # Do not consult QHeaderView hidden state here: frozen columns are
        # implemented by hiding sections in the main view and showing them in
        # the frozen overlay, but they are still visible to the user.
        visible_cols = list(enumerate(cols))
        # Disambiguate duplicate Chinese labels by suffixing with column key.
        label_index = {}
        labels = []
        for _, c in visible_cols:
            base = c.label or c.key
            if base in label_index:
                label_index[base] += 1
                labels.append(f"{base} ({c.key})")
            else:
                label_index[base] = 1
                labels.append(base)

        out = []
        row_count = model.rowCount()
        from PyQt6.QtCore import Qt as _Qt
        for r in range(row_count):
            if grid.isRowHidden(r):
                continue
            row_dict = {}
            for (i, _), label in zip(visible_cols, labels):
                ix = model.index(r, i)
                val = model.data(ix, _Qt.ItemDataRole.DisplayRole)
                row_dict[label] = "" if val is None else str(val)
            out.append(row_dict)
        return out

    def export_rows(self):
        rows = []
        source_records = self.table_model.records if self.group_by_cost_code else self.filtered_records
        for record in source_records:
            row = {}
            for key, label in self.table_model.COLUMNS:
                if key == "attachment_display":
                    if record.get("_row_type") == "cost_subtotal":
                        row[label] = record.get("attachment_display", "")
                    else:
                        row[label] = f"{record.get('has_attachment', '')} / {record.get('attachment_count') or '未提供'}"
                elif key == "link_action":
                    row[label] = record.get("link", "")
                elif key == "folder_action":
                    row[label] = ""
                else:
                    row[label] = record.get(key, "")
            rows.append(row)
        return rows

    def select_directory(self):
        dir_path = QFileDialog.getExistingDirectory(self, "选择文件保存主目录")
        if dir_path:
            self.save_dir = dir_path
            self.lbl_dir_status.setText(f"已选择: {self.save_dir}")
            self.lbl_dir_status.setStyleSheet("color: #188038; font-weight: bold;")
            self.check_ready()

    def check_ready(self):
        records = self._download_source_records()
        downloadable = any(record.get("link") for record in records)
        ready = bool(self.save_dir and downloadable and not self.download_active and not self.refresh_active())
        self.btn_start.setEnabled(ready)
        self.btn_start.setStyleSheet("background-color: #1a73e8; color: white; font-weight: bold;" if ready else "")

    def _download_source_records(self):
        if USE_NEW_GRID and self._v2_dyn_grid is not None:
            return self._v2_download_records_from_grid()
        return list(self.filtered_records)

    def _v2_download_records_from_grid(self):
        try:
            rows = self._v2_dyn_grid.grid_model().rows()
        except Exception:
            rows = []
        seen = set()
        out = []
        for grow in rows:
            if getattr(grow, "is_group", False) or getattr(grow, "record_id", -1) < 0:
                continue
            rid = grow.record_id
            if rid in seen:
                continue
            seen.add(rid)
            rec = next((r for r in self.filtered_records if r.get("record_id") == rid), None)
            if rec is None:
                source = self._record_by_id(rid)
                rec = self._record_to_legacy_dict(source) if source is not None else None
            if rec is not None:
                out.append(rec)
        return out

    def build_worker_data(self, source_records):
        worker_data = []
        save_mode = self.cmb_save_mode.currentData()
        for row, record in enumerate(source_records):
            if not record.get("link"):
                continue
            task = record.copy()
            task["row_idx"] = row
            task["save_mode"] = save_mode
            worker_data.append(task)
        return worker_data

    def connect_download_worker(self):
        self.worker.update_task_status.connect(self.update_row_status)
        self.worker.update_file_count.connect(self.update_row_file_count)
        self.worker.update_actual_count.connect(self.update_row_actual_count)
        self.worker.update_validation.connect(self.update_row_validation)
        self.worker.update_task_progress.connect(self.update_row_progress)
        self.worker.update_global_stats.connect(self.update_global_dash)
        self.worker.require_login_signal.connect(self.show_login_warning)
        self.worker.finished_signal.connect(self.on_download_finished)

    def prepare_download_ui(self, worker_data):
        self.download_active = True
        self.download_start_time = time.time()
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.btn_retry_failed.setEnabled(False)
        self.btn_auto_excel.setEnabled(False)
        self.btn_refresh_lark_data.setEnabled(False)
        self.btn_select_excel.setEnabled(False)
        self.btn_select_dir.setEnabled(False)
        self.cmb_save_mode.setEnabled(False)
        self.set_table_sorting_enabled(False)
        self.failed_task_list = []
        self.task_list = [task.copy() for task in worker_data]
        self.active_tasks_by_row = {task["row_idx"]: task.copy() for task in worker_data}
        self._v2_download_status_by_record = {}
        for task in worker_data:
            rid = task.get("record_id")
            if rid is None:
                continue
            self._v2_download_status_by_record[rid] = {
                "actual": 0,
                "expected": parse_int(task.get("attachment_count", 0)) or "?",
                "status": "等待中",
                "validation": "等待校验",
                "progress": "0%",
            }
        self.lbl_task_stats.setText(f"数量：总{len(worker_data)} 已下载0 剩余{len(worker_data)} 成功0 失败0")
        self.lbl_file_stats.setText("文件：成功0")
        self._v2_refresh_download_cells()

    def start_download_initial(self):
        self.auto_retries_current = 0
        self.start_download()

    def start_download(self):
        if self.refresh_active():
            QMessageBox.information(self, "正在更新", "当前正在更新 Lark/Ramp 数据源，请等待完成后再下载。")
            return
        worker_data = self.build_worker_data(self._download_source_records())
        if not worker_data:
            QMessageBox.information(self, "无可下载任务", "当前筛选结果没有可下载链接。")
            return
        self.prepare_download_ui(worker_data)
        self.worker = DownloadWorker(worker_data, self.save_dir, self.chk_show_browser.isChecked())
        self.connect_download_worker()
        self.worker.emit_global_stats()
        self.worker.start()

    def download_single_record(self, row, record):
        # Item 18 fix: support single-row right-click downloads correctly.
        # Previously this always prompted for a folder + used SAVE_MODE_FLAT
        # which dumped files directly into the chosen dir with no per-task
        # subfolder, so the download_index couldn't distinguish multiple
        # single-row downloads. We now reuse the configured save_dir +
        # save_mode by default and only prompt as a last resort.
        if self.download_active:
            QMessageBox.information(self, "正在下载", "当前已有下载任务运行，请完成或取消后再执行单个下载。")
            return
        if not record.get("link"):
            QMessageBox.information(self, "无法下载", "该流程没有可下载链接。")
            return
        target_dir = self.save_dir
        save_mode = self.cmb_save_mode.currentData() if self.save_dir else None
        if not target_dir:
            target_dir = QFileDialog.getExistingDirectory(self, "选择此行附件保存文件夹")
            if not target_dir:
                return
            save_mode = SAVE_MODE_DIRECT  # always create a named sub-folder
        task = record.copy()
        # row_idx must reference the *active* filtered_records list so the
        # worker callbacks land on the right row even after subsequent
        # filtering. Resolve via record_id to be safe.
        rid = record.get("record_id")
        try:
            actual_row = next(
                i for i, r in enumerate(self.filtered_records)
                if r.get("record_id") == rid
            )
        except StopIteration:
            actual_row = row
        task["row_idx"] = actual_row
        task["save_mode"] = save_mode or SAVE_MODE_DIRECT
        worker_data = [task]
        self.prepare_download_ui(worker_data)
        self.worker = DownloadWorker(worker_data, target_dir, self.chk_show_browser.isChecked())
        self.connect_download_worker()
        self.worker.emit_global_stats()
        self.worker.start()

    def pause_download(self):
        if self.worker:
            self.worker.pause()
            self.btn_pause.setEnabled(False)
            self.btn_resume.setEnabled(True)
            self.lbl_task_stats.setText(self.lbl_task_stats.text() + " | 已暂停")

    def resume_download(self):
        if self.worker:
            self.worker.resume()
            self.btn_pause.setEnabled(True)
            self.btn_resume.setEnabled(False)

    def cancel_download(self, silent=False):
        if self.worker:
            self.worker.stop()
        self.download_active = False
        self.btn_pause.setEnabled(False)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.btn_auto_excel.setEnabled(True)
        self.btn_refresh_lark_data.setEnabled(True)
        self.btn_select_excel.setEnabled(True)
        self.btn_select_dir.setEnabled(True)
        self.cmb_save_mode.setEnabled(True)
        self.set_table_sorting_enabled(True)
        self.check_ready()
        if not silent:
            QMessageBox.information(self, "已取消", "当前下载任务已请求取消。正在处理的浏览器动作会尽快停止。")

    def confirm_cancel_for_refilter(self):
        reply = QMessageBox.question(
            self,
            "正在下载",
            "当前正在下载。如果重新筛选，下载将自动取消。\n\n是否取消下载并继续筛选？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.cancel_download(silent=True)
            return True
        return False

    def show_login_warning(self):
        QMessageBox.information(self, "需要授权", "系统检测到您尚未登录飞书。\n\n请在刚刚弹出的浏览器窗口中完成登录，程序会自动识别并继续执行接下来的下载任务。")

    def on_download_finished(self):
        self.download_active = False
        if self.failed_task_list and self.auto_retries_current < self.MAX_AUTO_RETRIES:
            # Item 16: exponential back-off (5s / 15s / 60s / 300s).
            delay_idx = min(self.auto_retries_current, len(self.AUTO_RETRY_DELAYS_MS) - 1)
            delay = self.AUTO_RETRY_DELAYS_MS[delay_idx]
            self.auto_retries_current += 1
            self.lbl_task_stats.setText(
                self.lbl_task_stats.text()
                + f" | 第 {self.auto_retries_current}/{self.MAX_AUTO_RETRIES} 次自动重试（{delay // 1000}秒后开始）"
            )
            QTimer.singleShot(delay, self.auto_execute_retry)
            return
        self.btn_auto_excel.setEnabled(True)
        self.btn_refresh_lark_data.setEnabled(True)
        self.btn_select_excel.setEnabled(True)
        self.btn_select_dir.setEnabled(True)
        self.cmb_save_mode.setEnabled(True)
        self.set_table_sorting_enabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.check_ready()
        self.btn_retry_failed.setEnabled(len(self.failed_task_list) > 0)
        if self.failed_task_list:
            QMessageBox.warning(self, "部分任务未完成", f"经过 {self.auto_retries_current} 次自动重试后，仍有 {len(self.failed_task_list)} 个任务未能下载完整。\n\n请查阅表格中的错误原因，可继续手动重试。")
        else:
            QMessageBox.information(self, "完成", "筛选出的附件已按照数量校验规则执行完毕。")

    def auto_execute_retry(self):
        # Auto-retry: do NOT touch the filter view; just re-enqueue the
        # currently-failed tasks (item 16).
        if not self.failed_task_list:
            return
        # Use the same retry path as the manual button.
        self.retry_failed_tasks()

    def retry_failed_tasks(self):
        # Item 16 fix: previously this replaced filtered_records with just the
        # failed ones, which destroyed the user's current filter view. Now we
        # keep the display intact, paint the failed rows yellow, and enqueue
        # only the failed tasks for re-download.
        if not self.failed_task_list:
            QMessageBox.information(self, "提示", "当前没有失败任务可重试。")
            return
        failed_ids = {item.get("record_id") for item in self.failed_task_list}
        # Highlight failed rows yellow (will be cleared as they succeed).
        if hasattr(self.table_model, "set_retry_highlight"):
            try:
                self.table_model.set_retry_highlight(failed_ids)
            except Exception:
                pass
        # Phase 13.2 — also highlight failed L1 rows in the v2 grid.
        if USE_NEW_GRID and self._v2_dyn_grid is not None:
            try:
                # v2 grid keys rows by composite row_id (e.g. "42-L1"); map
                # failed record_ids to all of their split rows so children
                # are highlighted too.
                row_ids = set()
                eng = self._lark_pro_split_engine
                if eng is not None:
                    for rid in failed_ids:
                        for r in eng.rows_by_record.get(rid, []):
                            row_ids.add(r.row_id)
                if row_ids:
                    self._v2_dyn_grid.mark_retry(row_ids)
            except Exception as e:
                print(f"v2 mark_retry warning: {e}")
        # Build worker data from the failed tasks without changing filter view.
        worker_data = []
        for item in self.failed_task_list:
            task = item.copy()
            rid = task.get("record_id")
            try:
                task["row_idx"] = next(
                    i for i, r in enumerate(self.filtered_records)
                    if r.get("record_id") == rid
                )
            except StopIteration:
                pass
            worker_data.append(task)
        self.failed_task_list = []
        self.btn_retry_failed.setEnabled(False)
        if not worker_data:
            return
        self.prepare_download_ui(worker_data)
        self.worker = DownloadWorker(worker_data, self.save_dir, self.chk_show_browser.isChecked())
        self.connect_download_worker()
        self.worker.emit_global_stats()
        self.worker.start()

    def open_link(self, row):
        record = self.record_at_model_row(row)
        if not record:
            return
        url = clean_text(record.get("link", ""))
        if not url:
            QMessageBox.information(self, "提示", "该流程没有链接。")
            return
        webbrowser.open(url)

    def open_task_folder(self, row):
        record = self.record_at_model_row(row)
        if not record:
            return
        if not self.save_dir:
            QMessageBox.information(self, "提示", "请先选择保存地址。")
            return
        record = record.copy()
        record["save_mode"] = self.cmb_save_mode.currentData()
        folder_path = build_task_dir(self.save_dir, record)
        if not os.path.isdir(folder_path):
            QMessageBox.information(self, "提示", f"该任务文件夹还不存在：\n{folder_path}")
            return
        os.startfile(folder_path)

    def translate_selected_legacy_cells(self, table=None, fallback_index=None):
        table = table or self.table
        try:
            indexes = table.selectionModel().selectedIndexes() if table.selectionModel() else []
            if not indexes and fallback_index is not None and fallback_index.isValid():
                indexes = [fallback_index]
            indexes = sorted(
                (ix for ix in indexes if ix.isValid()),
                key=lambda ix: (ix.row(), ix.column()),
            )
            items = []
            for ix in indexes:
                label = self.table_model.column_label(ix.column())
                text = clean_text(self.table_model.data(ix, Qt.ItemDataRole.DisplayRole))
                if text:
                    items.append((ix.row() + 1, label, text))
            self.translate_cell_texts(items)
        except Exception as e:
            QMessageBox.warning(self, "翻译失败", f"读取选区失败：\n{e}")

    def translate_cell_text(self, text):
        self.translate_cell_texts([(1, "当前单元格", clean_text(text))])

    def translate_cell_texts(self, items):
        items = [(row, label, clean_text(text)) for row, label, text in (items or []) if clean_text(text)]
        if not items:
            QMessageBox.information(self, "翻译", "所选单元格没有可翻译内容。")
            return
        if not self._ensure_deepseek_translation_config():
            return
        if self._translation_worker is not None and self._translation_worker.isRunning():
            return
        worker = TranslationWorker(items, db=getattr(self, "_lark_pro_db", None), timeout_seconds=15, parent=self)
        self._translation_worker = worker
        self._translation_progress = None
        worker.finished_ok.connect(self._on_translation_finished)
        worker.failed.connect(self._on_translation_failed)
        worker.finished.connect(lambda: setattr(self, "_translation_worker", None))
        worker.start()

    def _ensure_deepseek_translation_config(self):
        try:
            from lark_pro.services.translate import load_translation_api_key, store_translation_api_key
            if load_translation_api_key():
                return True
        except Exception:
            load_translation_api_key = None
            store_translation_api_key = None
        msg = QMessageBox(self)
        msg.setWindowTitle("翻译设置")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText("翻译专用 DeepSeek API Key 未配置。")
        msg.setInformativeText("翻译功能与 AI 数据分析使用独立配置；请为右键翻译单独保存 API Key。")
        settings_button = msg.addButton("保存翻译 Key", QMessageBox.ButtonRole.ActionRole)
        msg.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
        msg.exec()
        if msg.clickedButton() == settings_button:
            key, ok = QInputDialog.getText(
                self,
                "翻译 API Key",
                "请输入翻译专用 DeepSeek API Key：",
                QLineEdit.EchoMode.Password,
            )
            if not ok or not clean_text(key):
                return False
            try:
                if store_translation_api_key is None:
                    from lark_pro.services.translate import (
                        load_translation_api_key as _load_key,
                        store_translation_api_key as _store_key,
                    )
                    _store_key(clean_text(key))
                else:
                    store_translation_api_key(clean_text(key))
                    _load_key = load_translation_api_key
                if not _load_key():
                    raise RuntimeError("Key 已提交保存，但无法从系统 keyring 读取，请检查 Windows 凭据管理器或 keyring 后端。")
                return True
            except Exception as e:
                QMessageBox.warning(self, "翻译设置", f"保存翻译 API Key 失败：\n{e}")
                return False
        return False

    def _on_translation_finished(self, translated, source_text, item_count):
        msg = QMessageBox(self)
        msg.setWindowTitle("翻译结果")
        msg.setText(translated)
        msg.setDetailedText(f"原文（{item_count} 个单元格，DeepSeek deepseek-v4-flash）：\n{source_text}")
        copy_button = msg.addButton("复制译文", QMessageBox.ButtonRole.ActionRole)
        msg.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
        msg.exec()
        if msg.clickedButton() == copy_button:
            QApplication.clipboard().setText(translated)

    def _on_translation_failed(self, error):
        msg = QMessageBox(self)
        msg.setWindowTitle("翻译失败")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(str(error))
        msg.setInformativeText("请检查翻译专用 DeepSeek API Key、模型权限和网络状态。")
        settings_button = None
        if "API Key" in str(error) or "未配置" in str(error):
            settings_button = msg.addButton("保存翻译 Key", QMessageBox.ButtonRole.ActionRole)
        msg.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
        msg.exec()
        if settings_button is not None and msg.clickedButton() == settings_button:
            self._ensure_deepseek_translation_config()

    def update_row_status(self, row, text):
        self._update_v2_download_status(row, status=text)
        if row < len(self.filtered_records):
            self.filtered_records[row]["task_status_text"] = text
        self.table_model.update_record(row, {"task_status_text": text})
        if row in self.active_tasks_by_row:
            task_copy = self.active_tasks_by_row[row].copy()
            task_copy["task_status_text"] = text
            if any(mark in text for mark in ["失败", "超时", "未定位到下载入口", "未捕获下载", "❌", "数量不符"]):
                if not any(item.get("record_id") == task_copy.get("record_id") for item in self.failed_task_list):
                    self.failed_task_list.append(task_copy)
                    self.btn_retry_failed.setEnabled(True)

    def update_row_file_count(self, row, count):
        value = f"{count} 个文件"
        self._update_v2_download_status(row, expected=count)
        if row < len(self.filtered_records):
            self.filtered_records[row]["web_count_text"] = value
        self.table_model.update_record(row, {"web_count_text": value})

    def update_row_actual_count(self, row, count):
        value = f"{count}"
        self._update_v2_download_status(row, actual=count)
        if row < len(self.filtered_records):
            self.filtered_records[row]["actual_count_text"] = value
        self.table_model.update_record(row, {"actual_count_text": value})

    def update_row_validation(self, row, text):
        self._update_v2_download_status(row, validation=text)
        if row < len(self.filtered_records):
            self.filtered_records[row]["validation_text"] = text
        self.table_model.update_record(row, {"validation_text": text})

    def update_row_progress(self, row, downloaded, total):
        text = f"已下 {downloaded}/{total}" if total else "0%"
        self._update_v2_download_status(row, actual=downloaded, expected=total, progress=text)
        if row < len(self.filtered_records):
            self.filtered_records[row]["progress_text"] = text
        self.table_model.update_record(row, {"progress_text": text})

    def _update_v2_download_status(self, row, **updates):
        task = (getattr(self, "active_tasks_by_row", {}) or {}).get(row)
        if not task:
            return
        rid = task.get("record_id")
        if rid is None:
            return
        status = self._v2_download_status_by_record.setdefault(rid, {})
        status.update({k: v for k, v in updates.items() if v is not None})
        if "validation" in updates:
            status.setdefault("status", task.get("task_status_text", ""))
        task.update({
            "task_status_text": status.get("status", task.get("task_status_text", "")),
            "web_count_text": f"{status.get('expected', '?')} 个文件",
            "actual_count_text": str(status.get("actual", 0)),
            "validation_text": status.get("validation", ""),
            "progress_text": status.get("progress", ""),
        })
        self.active_tasks_by_row[row] = task
        self._v2_refresh_download_cells(record_id=rid)

    def _v2_refresh_download_cells(self, record_id=None):
        if not USE_NEW_GRID or self._v2_dyn_grid is None:
            return
        try:
            model = self._v2_dyn_grid.grid_model()
            rows = model._rows
            cols = model._cols
            col_idx = next((i for i, c in enumerate(cols) if c.key == "download_info"), -1)
            changed_rows = []
            for idx, grow in enumerate(rows):
                if record_id is not None and grow.record_id != record_id:
                    continue
                st = self._v2_download_status_by_record.get(grow.record_id)
                if not st:
                    continue
                actual = st.get("actual", 0)
                expected = st.get("expected", "?")
                status = st.get("status", "")
                progress = st.get("progress", "")
                validation = st.get("validation", "")
                grow.cells["download_info"] = f"{actual}/{expected} {progress} {status} {validation}".strip()
                changed_rows.append(idx)
            if changed_rows and col_idx >= 0:
                for idx in changed_rows:
                    model.dataChanged.emit(model.index(idx, col_idx), model.index(idx, col_idx))
            self._v2_update_grid_summary_bar()
        except Exception as e:
            print(f"_v2_refresh_download_cells warning: {e}")

    def update_global_dash(self, total_success, completed_tasks, failed_tasks, skipped_tasks, remaining_tasks, elapsed_sec):
        total_tasks = completed_tasks + failed_tasks + skipped_tasks + remaining_tasks
        done = completed_tasks + failed_tasks + skipped_tasks
        avg = elapsed_sec / done if done else 0
        estimated_total = avg * total_tasks if done else 0
        remaining_sec = max(estimated_total - elapsed_sec, 0)
        self.lbl_task_stats.setText(f"数量：总{total_tasks} 已下载{done} 剩余{remaining_tasks} 成功{completed_tasks} 失败{failed_tasks} 跳过{skipped_tasks}")
        self.lbl_file_stats.setText(f"文件：成功{total_success}")
        self.lbl_time_stats.setText(
            f"时间：预测总时间{self.format_seconds(estimated_total)} 已用{self.format_seconds(elapsed_sec)} 剩余{self.format_seconds(remaining_sec)}"
        )

    def format_seconds(self, seconds):
        m, s = divmod(int(seconds), 60)
        h, m = divmod(m, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"

    def show_about(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("软件信息")
        dialog.resize(520, 360)
        layout = QVBoxLayout(dialog)
        info = QLabel(
            "软件名称：Lark&Ramp数据中心\n"
            "当前版本：v2.0\n"
            "发布时间：2026-05-14\n"
            "创建人：tanghuaixin\n\n"
            "主要功能：\n"
            "1. 后台获取并导入 Lark/Ramp 动态数据。\n"
            "2. 支持门牌号、数据源、流程状态、组合条件和表头二次筛选。\n"
            "3. 支持成本代码归类、小计汇总、动态金额统计、复制和导出 Excel/CSV。\n"
            "4. 支持 Ctrl+F 检索、右键翻译、打开流程链接、单行/批量下载 Lark 附件。\n"
            "5. 支持列显示隐藏、独立窗口查看、下载暂停/继续/取消与失败重试。\n\n"
            "提示：Ramp 文件请到 Ramp 官网批量下载。"
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        actions = QHBoxLayout()
        btn_select_excel = QPushButton("选择 Excel 文件")
        btn_format_help = QPushButton("格式说明")
        btn_close = QPushButton("关闭")
        actions.addWidget(btn_select_excel)
        actions.addWidget(btn_format_help)
        actions.addStretch()
        actions.addWidget(btn_close)
        layout.addLayout(actions)

        btn_select_excel.clicked.connect(lambda: (dialog.accept(), self.select_excel_file()))
        btn_format_help.clicked.connect(self.show_excel_requirements)
        btn_close.clicked.connect(dialog.accept)
        dialog.exec()

if __name__ == '__main__':
    try:
        from lark_pro.services.error_guard import (
            build_safe_application_class,
            install_global_exception_guard,
        )
        install_global_exception_guard(os.path.join(resolve_script_dir(), "logs"))
        QApplicationClass = build_safe_application_class(QApplication)
    except Exception:
        QApplicationClass = QApplication
    app = QApplicationClass(sys.argv)
    app.setStyle('Fusion')
    ex = MainWindow()
    ex.show()
    sys.exit(app.exec())