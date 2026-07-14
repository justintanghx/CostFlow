"""Pure-data constants shared across the app.

Extracted from ``CostFlow.py`` so domain helpers can depend on them without
importing the monolith. Keep this module free of side effects and heavy
imports.
"""

# Lark approval statuses (column C values that mark a row as a Lark request).
LARK_STATUSES = ["Approved", "Recalled", "Rejected", "Under Review"]

# Download save-folder layout modes (stored as combo-box userData).
SAVE_MODE_DIRECT = "direct"
SAVE_MODE_COST_CODE = "cost_code"
SAVE_MODE_FLAT = "flat"

# Data-source identifiers and their human-readable labels.
SOURCE_SPEED_LARK = "speed_lark"
SOURCE_PAYMENT_LARK = "payment_lark"
SOURCE_RAMP = "ramp"
SOURCE_PROJECT = "project"
SOURCE_LABELS = {
    SOURCE_SPEED_LARK: "Speed Lark",
    SOURCE_PAYMENT_LARK: "Payment Lark",
    SOURCE_RAMP: "Ramp",
    SOURCE_PROJECT: "Project",
}

# 识别「无法对应主数据」与「空」两类合成桶标签 (项目/供应商筛选 + 识别列显示)。
# owner 口径(2026-06-06): 无法对应 = 有名字但在标准表里找不到/多义; 空 = 名字本身为空。
EMPTY_PROJECT_LABEL = "空项目名称"
UNMATCHED_PROJECT_LABEL = "无法与标准项目名称对应"
EMPTY_VENDOR_LABEL = "空收款单位"
UNMATCHED_VENDOR_LABEL = "无法与标准供应商名称对应"

# Maps raw category text (casefolded) to the canonical display type label.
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

# PostgreSQL-authority mode is fail-closed: every SQLite table that is not
# listed here is treated as shared business state and cannot be written after
# the cloud session barrier opens.  Keep this allowlist limited to device-only
# state that cannot change another user's business result.
CLOUD_AUTHORITY_LOCAL_WRITE_ALLOWLIST = frozenset(
    {
        "downloads_index",
        "settings",
        "translation_cache",
    }
)

# Authoritative flow-projection runtime and exact staging-performance contract.
FLOW_PROJECTION_LEAF_INSERT_BATCH_SIZE = 1_000
FLOW_PROJECTION_COPY_BUFFER_BYTES = 1024 * 1024
FLOW_PROJECTION_PARALLEL_THRESHOLD = 2_000
FLOW_PROJECTION_WORKER_LIMIT = 4
FLOW_PROJECTION_RELEASE_VERSION = "2.2.2"
FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCES = 30_141
FLOW_PROJECTION_EXPECTED_SPLIT_REFERENCE_ROWS = 43_315
FLOW_PROJECTION_PRODUCTION_TARGET_SECONDS = 15.0
FLOW_PROJECTION_PRODUCTION_HARD_SECONDS = 30.0
FLOW_PROJECTION_DOUBLE_TARGET_SECONDS = 30.0
FLOW_PROJECTION_DOUBLE_HARD_SECONDS = 60.0
FLOW_PROJECTION_RATIO_TARGET = 2.2
FLOW_PROJECTION_RATIO_HARD = 2.5
FLOW_PROJECTION_MEASUREMENT_CPU_COUNT = 4
FLOW_PROJECTION_MEASUREMENT_MEMORY_BYTES = 8 * 1024**3

# --- Lark / Ramp browser-automation source configuration ---------------------
# Bitable export URLs, expected URL markers, sheet names and column extents used
# by the integration workers when exporting source files for SQLite ingestion.
LARK_BASE_EXPORT_URL = "https://z1wxnr4c1l.sg.larksuite.com/base/YqjGbwqxLabsmls8Ss3utAltsXd?table=tblyRUpzKNAi4Iet&view=vewVCvgw7k"
LARK_BASE_ID = "YqjGbwqxLabsmls8Ss3utAltsXd"
LARK_SOURCE_SHEET_NAME = "Construction Cost Request"
LARK_TARGET_WORKBOOK_NAME = "legacy_lark_ramp_staging.xlsx"
LARK_TARGET_SHEET_NAME = "Construction Cost Request"
LARK_DOWNLOAD_RANGE_TABLE_NAME = "Construction Cost Request"
LARK_EXPORT_MAX_COL = 84  # A:CF
LARK_FORMULA_START_ROW = 2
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
