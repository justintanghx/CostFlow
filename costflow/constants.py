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
    "scope.dynamic_cost": "线上动态成本",
}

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

# --- Lark / Ramp browser-automation source configuration ---------------------
# Bitable export URLs, expected URL markers, sheet names and column extents used
# by the integration workers (Speed Lark / Payment Lark / Ramp) when exporting
# source data into the local ``Lark&Ramp.xlsm`` workbook.
LARK_BASE_EXPORT_URL = "https://z1wxnr4c1l.sg.larksuite.com/base/YqjGbwqxLabsmls8Ss3utAltsXd?table=tblnO1OxDv2LiT2W&view=vewfF0B4Lw"
LARK_BASE_ID = "YqjGbwqxLabsmls8Ss3utAltsXd"
LARK_SOURCE_SHEET_NAME = "Construction Cost Request（1）（2）"
LARK_TARGET_WORKBOOK_NAME = "Lark&Ramp.xlsm"
LARK_TARGET_SHEET_NAME = "Construction Cost Request3"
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
