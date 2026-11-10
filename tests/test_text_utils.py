"""Unit tests for the pure helpers extracted into costflow.text_utils."""

import os
from datetime import date

import pandas as pd
import pytest

from costflow import text_utils as tu
from costflow.constants import SAVE_MODE_COST_CODE, SAVE_MODE_DIRECT, SAVE_MODE_FLAT

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, ""),
        (float("nan"), ""),
        ("nan", ""),
        ("None", ""),
        ("  hi  ", "hi"),
        (123, "123"),
    ],
)
def test_clean_text(value, expected):
    assert tu.clean_text(value) == expected


def test_classify_display_type_mapped():
    assert tu.classify_display_type("Speed Request1", "Approved") == "Speed Lark"
    assert tu.classify_display_type("Payment - Entity Expense", "") == "Payment - Entity Expense"


def test_classify_display_type_ramp_and_status_fallback():
    assert tu.classify_display_type("anything", "Ramp") == "Ramp"
    assert tu.classify_display_type("Unknown Cat", "Approved") == "Speed Lark"
    assert tu.classify_display_type("Unknown Cat", "NotAStatus") == "Unknown Cat"


@pytest.mark.parametrize(
    "value,expected",
    [(5, 5), (5.0, 5), ("abc 42 xyz", 42), ("none", 0)],
)
def test_parse_int(value, expected):
    assert tu.parse_int(value) == expected


@pytest.mark.parametrize(
    "has_attachment,attachment_count,expected",
    [
        ("无", "2 attachment(s)", "有/2"),
        ("有", "1 attachment(s)", "有/1"),
        ("Yes", "", "有"),
        ("Y", "", "有"),
        (True, "", "有"),
        ("No", "", "无"),
        (False, "", "无"),
    ],
)
def test_attachment_display_parses_lark_count_text(has_attachment, attachment_count, expected, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    assert tu.attachment_display(has_attachment, attachment_count) == expected


def test_attachment_display_uses_current_language_without_changing_presence():
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    try:
        set_language("en")
        assert tu.attachment_display("Y", 2) == "Yes/2"
        assert tu.attachment_display(False, 0) == "No"
        assert tu.attachment_present("Y") is True
        assert tu.attachment_present("N") is False
    finally:
        set_language(previous_language)


def test_normalize_for_search():
    assert tu.normalize_for_search("Hello, World! 123") == "helloworld123"
    assert tu.normalize_for_search("门牌 A-1") == "门牌a1"


def test_safe_folder_name():
    assert tu.safe_folder_name('a/b:c*?"<>|d') == "a_b_c_d"
    assert tu.safe_folder_name("", fallback="X") == "X"
    assert tu.safe_folder_name("  . ", fallback="X") == "X"


def test_text_contains_term():
    assert tu.text_contains_term("Hello World", "world") is True
    assert tu.text_contains_term("Hello", "bye") is False


def test_tokenize_door_numbers():
    assert tu.tokenize_door_numbers("A1, B-2 / C3") == ["A1", "B", "2", "C3"]


def test_contains_any_keyword():
    assert tu.contains_any_keyword("The Ramp report", ["ramp"]) is True
    assert tu.contains_any_keyword("nothing", ["ramp", "lark"]) is False


def test_fuzzy_match_score():
    assert tu.fuzzy_match_score("", "anything") == 1.0
    assert tu.fuzzy_match_score("abc", "xxabcxx") == 1.0
    assert tu.fuzzy_match_score("abc", "") == 0.0
    assert 0.0 < tu.fuzzy_match_score("abc", "abd") < 1.0


def test_parse_amount():
    assert tu.parse_amount("$1,234.50") == 1234.5
    assert tu.parse_amount("-99") == -99.0
    assert tu.parse_amount("") == 0.0
    assert tu.parse_amount("no number") == 0.0


def test_parse_payment_date():
    assert tu.parse_payment_date("20260115") == date(2026, 1, 15)
    assert tu.parse_payment_date("2026-01-15 stuff") == date(2026, 1, 15)
    assert tu.parse_payment_date("123") is None
    assert tu.parse_payment_date("20261399") is None


def test_build_task_dir_flat():
    assert tu.build_task_dir("/base", {"save_mode": SAVE_MODE_FLAT}) == "/base"


def test_build_task_dir_ramp():
    task = {
        "save_mode": SAVE_MODE_DIRECT,
        "source_type": "Ramp",
        "payer": "Acme",
        "process_id": "20260115-0001",
    }
    assert tu.build_task_dir("/base", task) == os.path.join("/base", "Ramp-Acme-20260115")


def test_build_task_dir_speed_and_cost_code():
    speed = {"save_mode": SAVE_MODE_DIRECT, "display_type": "Speed Lark", "process_id": "77"}
    assert tu.build_task_dir("/base", speed) == os.path.join(
        "/base", "Speed Construction Cost Request-77"
    )
    cost = {
        "save_mode": SAVE_MODE_COST_CODE,
        "display_type": "Speed Lark",
        "process_id": "77",
        "cost_code": "01-200",
    }
    assert tu.build_task_dir("/base", cost) == os.path.join(
        "/base", "01-200", "Speed Construction Cost Request-77"
    )


def test_parse_excel_records_from_df():
    cols = list(range(18))
    rows = [
        # Lark row
        [
            "Speed Request1",
            "REQ-1",
            "Approved",
            "Foundation",
            "Y",
            "http://x",
            3,
            "reason",
            "detail",
            "",
            "01-200",
            "PayerCo",
            "PayeeCo",
            "1,000.00",
            "",
            "",
            "101",
            "102",
        ],
        # Ramp row
        [
            "",
            "20260115-9",
            "Ramp",
            "Lunch",
            "N",
            "",
            0,
            "",
            "",
            "",
            "",
            "RampPayer",
            "",
            "55.50",
            "",
            "",
            "",
            "",
        ],
        # ignored row (status not Lark/Ramp)
        ["x", "y", "DraftOnly", "", "", "", 0, "", "", "", "", "", "", "", "", "", "", ""],
    ]
    df = pd.DataFrame(rows, columns=cols)
    records = tu.parse_excel_records_from_df(df)

    assert len(records) == 2
    lark, ramp = records
    assert lark["source_type"] == "Lark"
    assert lark["display_type"] == "Speed Lark"
    assert lark["process_id"] == "REQ-1"
    assert lark["cost_code"] == "01-200"
    assert lark["amount_value"] == 1000.0
    assert lark["door_numbers"] == "101 | 102"
    assert lark["door_tokens"] == {"101", "102"}

    assert ramp["source_type"] == "Ramp"
    assert ramp["display_type"] == "Ramp"
    assert ramp["payment_date"] == date(2026, 1, 15)
    assert ramp["amount_value"] == 55.5


def test_split_helpers_delegate_to_filter_terms():
    # filter_terms splits on the unescaped "||" token, never on commas.
    assert tu.split_multi_value("a || b") == ["a", "b"]
    assert tu.split_multi_value("Speed, Inc.") == ["Speed, Inc."]
    assert "" in tu.split_filter_terms("a || || b")


def test_download_controller_uses_canonical_text_utils():
    # build_task_dir / parse_int moved with the download cluster into DownloadMixin;
    # the controller must reference the canonical costflow.text_utils functions.
    from costflow.app.controllers import download_controller as dc

    assert dc.build_task_dir is tu.build_task_dir
    assert dc.parse_int is tu.parse_int
