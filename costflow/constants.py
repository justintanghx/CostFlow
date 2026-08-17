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
FLOW_PROJECTION_REUSED_SOURCE_KEYS = (
    SOURCE_SPEED_LARK,
    SOURCE_PAYMENT_LARK,
)
SOURCE_PROJECT = "project"
RAMP_FORM_KEYS = ("other_ramp", "construction_ramp")
RAMP_SNAPSHOT_MODE = "complete_form"
RAMP_IDENTITY_VERSION = "ramp.identity.v2"
SOURCE_IMPORT_CONFIRM_TIMEOUT_SECONDS = 300.0
LARK_SOURCE_IMPORT_TIMEOUT_SECONDS = 900.0
COMPUTE_JOB_RUN_TIMEOUT_SECONDS = 300.0
SOURCE_LABELS = {
    SOURCE_SPEED_LARK: "Speed Lark",
    SOURCE_PAYMENT_LARK: "Payment Lark",
    SOURCE_RAMP: "Ramp",
    SOURCE_PROJECT: "Project",
}
SPLIT_ROW_LEVEL_LABELS = (
    "无需拆分行",
    "流程行",
    "拆分项目行",
    "拆分科目行",
)
SPLIT_ROW_TYPE_KEYS = (
    "split.row_type.none",
    "split.row_type.flow",
    "split.row_type.project",
    "split.row_type.cost_code",
)


def split_row_type_key(level: object) -> str:
    try:
        index = int(level)
    except (TypeError, ValueError):
        index = 0
    if not 0 <= index < len(SPLIT_ROW_TYPE_KEYS):
        index = len(SPLIT_ROW_TYPE_KEYS) - 1
    return SPLIT_ROW_TYPE_KEYS[index]

# Synthetic recognition buckets use reserved, language-neutral identities.
# Render them only at a UI/export boundary; never compare translated labels.
EMPTY_PROJECT_BUCKET_ID = "__costflow_bucket__:project:empty"
UNMATCHED_PROJECT_BUCKET_ID = "__costflow_bucket__:project:unmatched"
EMPTY_VENDOR_BUCKET_ID = "__costflow_bucket__:vendor:empty"
UNMATCHED_VENDOR_BUCKET_ID = "__costflow_bucket__:vendor:unmatched"
UNCATEGORIZED_COST_CODE_BUCKET_ID = "__costflow_bucket__:cost_code:uncategorized"

# Compatibility aliases for older imports. Despite the historical ``LABEL``
# suffix, these values are identities now, not user-facing text.
EMPTY_PROJECT_LABEL = EMPTY_PROJECT_BUCKET_ID
UNMATCHED_PROJECT_LABEL = UNMATCHED_PROJECT_BUCKET_ID
EMPTY_VENDOR_LABEL = EMPTY_VENDOR_BUCKET_ID
UNMATCHED_VENDOR_LABEL = UNMATCHED_VENDOR_BUCKET_ID

LEGACY_EMPTY_PROJECT_LABEL = "空项目名称"
LEGACY_UNMATCHED_PROJECT_LABEL = "无法与标准项目名称对应"
LEGACY_EMPTY_VENDOR_LABEL = "空收款单位"
LEGACY_UNMATCHED_VENDOR_LABEL = "无法与标准供应商名称对应"

BUCKET_TRANSLATION_KEYS = {
    EMPTY_PROJECT_BUCKET_ID: "bucket.project.empty",
    UNMATCHED_PROJECT_BUCKET_ID: "bucket.project.unmatched",
    EMPTY_VENDOR_BUCKET_ID: "bucket.vendor.empty",
    UNMATCHED_VENDOR_BUCKET_ID: "bucket.vendor.unmatched",
    UNCATEGORIZED_COST_CODE_BUCKET_ID: "bucket.cost_code.uncategorized",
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

# PostgreSQL-authority mode is fail-closed: every SQLite table that is not
# listed here is treated as shared business state and cannot be written after
# the cloud session barrier opens.  Keep this allowlist limited to device-only
# state that cannot change another user's business result.
CLOUD_AUTHORITY_LOCAL_WRITE_ALLOWLIST = frozenset(
    {
        "settings",
    }
)

# ``settings`` is the sole table that remains locally writable after the
# PostgreSQL authority barrier.  It is still not a free-form escape hatch:
# only device/runtime configuration keys that cannot change shared business
# results are readable or writable in cloud-authority mode.
CLOUD_AUTHORITY_DEVICE_SETTING_ALLOWLIST = frozenset(
    {
        "ai.gateway_url",
        "ai.vision_source",
        "cloud.admin_api_url",
        "cloud.business_api_read_models",
        "cloud.business_api_url",
        "cloud.force_password_change",
        "cloud.last_online_auth_ts",
        "cloud.machine_id",
        "cloud.password_enc",
        "cloud.remember",
        "cloud.remember_pw",
        "cloud.supabase_anon_key",
        "cloud.supabase_url",
        "cloud.user_email",
        "cloud.user_id",
        "cloud.username",
        "local_ai_base_url",
        "local_ai_enabled",
        "local_ai_model",
        "ui_language",
    }
)
CLOUD_AUTHORITY_DEVICE_SETTING_PREFIX_ALLOWLIST = (
    "diagnostics.",
    "imports.",
    "perf.",
    "ui.",
    "update.",
    "window.",
)

# Authoritative flow-projection runtime and exact staging-performance contract.
FLOW_PROJECTION_LEAF_INSERT_BATCH_SIZE = 1_000
FLOW_PROJECTION_COPY_BUFFER_BYTES = 1024 * 1024
FLOW_PROJECTION_PARALLEL_THRESHOLD = 2_000
FLOW_PROJECTION_WORKER_LIMIT = 4
FLOW_PROJECTION_MAX_SHARD_ROWS = 256
FLOW_PROJECTION_RELEASE_VERSION = "2.2.4"
FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS = {
    SOURCE_SPEED_LARK: 24_295,
    SOURCE_PAYMENT_LARK: 2_770,
    SOURCE_RAMP: 3_620,
}
FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCES = sum(
    FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS.values()
)
FLOW_PROJECTION_PRODUCTION_TARGET_SECONDS = 15.0
FLOW_PROJECTION_PRODUCTION_HARD_SECONDS = 30.0
FLOW_PROJECTION_DOUBLE_TARGET_SECONDS = 30.0
FLOW_PROJECTION_DOUBLE_HARD_SECONDS = 60.0
FLOW_PROJECTION_RATIO_TARGET = 2.2
FLOW_PROJECTION_RATIO_HARD = 2.5
FLOW_PROJECTION_MEASUREMENT_CPU_COUNT = 4
FLOW_PROJECTION_MEASUREMENT_MEMORY_BYTES = 4 * 1024**3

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
