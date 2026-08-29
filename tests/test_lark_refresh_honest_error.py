"""G1(owner 2026-06-23): Lark 更新失败时报**真因**, 别把"连不上飞书"误判成"找不到更多按钮/页面改版/无权限"。

复现背景: 网络/代理连不上飞书 Base 时, 页面只是空白转圈、最终落到 chrome-error。原 wait_for_bitable_ready
仅凭"URL 命中"就误判为就绪 → 接着去找"更多"按钮找不到 → 报误导信息。这里钉住修好的行为。
"""

from types import SimpleNamespace

import pytest

from costflow.constants import LARK_BASE_ID
from costflow.integrations.lark_refresh import (
    LarkLoginRequiredError,
    LarkPageUnreachableError,
    PaymentLarkRefreshWorker,
    SpeedLarkRefreshWorker,
)


class _FakeLocator:
    def __init__(self, selector, page):
        self.selector = selector
        self.page = page
        self.first = self

    def is_visible(self, timeout=0):
        return self.selector in self.page.visible

    def inner_text(self, timeout=0):
        return self.page.body_text


class _FakePage:
    """最小假 page: 只够 wait_for_bitable_ready / is_login_page 调用。"""

    def __init__(self, url, visible=None, body_text=""):
        self.url = url
        self.visible = set(visible or [])
        self.body_text = body_text

    def wait_for_load_state(self, *a, **k):
        pass

    def locator(self, selector):
        return _FakeLocator(selector, self)


@pytest.fixture
def worker(qapp, tmp_path):
    return SpeedLarkRefreshWorker(str(tmp_path))


def test_unreachable_error_is_not_login_error():
    # 连不上 ≠ 需要登录: 必须不被 run() 的登录重试逻辑(只 except LarkLoginRequiredError)误捕获。
    assert not issubclass(LarkPageUnreachableError, LarkLoginRequiredError)


def test_chrome_error_page_raises_unreachable(worker):
    # 页面落到 chrome 错误页 → 立刻报"连不上飞书"真因, 不傻等也不误判。
    page = _FakePage("chrome-error://chromewebdata/")
    with pytest.raises(LarkPageUnreachableError):
        worker.wait_for_bitable_ready(page, timeout=5, interactive_login=False)


def test_blank_spinner_not_treated_as_ready(worker):
    # URL 命中但 body 空白(转圈) → 不得误判为就绪; headless 短等后返回 False(交给上层报加载失败)。
    url = f"https://t.sg.larksuite.com/base/{LARK_BASE_ID}?table=tbl1"
    page = _FakePage(url, body_text="")
    assert worker.wait_for_bitable_ready(page, timeout=1, interactive_login=False) is False


def test_url_marker_with_real_content_is_ready(worker):
    # URL 命中且 body 有真实内容 → 就绪(保留原"URL 命中"兜底, 只是加了内容确认)。
    url = f"https://t.sg.larksuite.com/base/{LARK_BASE_ID}?table=tbl1"
    page = _FakePage(url, body_text="这是已经加载出来的多维表格内容，行行列列都在这里了")
    assert worker.wait_for_bitable_ready(page, timeout=5, interactive_login=False) is True


def test_toolbar_visible_is_ready(worker):
    # 工具栏元素可见 → 就绪(happy path 不受影响)。
    page = _FakePage("https://t.sg.larksuite.com/base/whatever", visible={".bitable-toolbar"})
    assert worker.wait_for_bitable_ready(page, timeout=5, interactive_login=False) is True


def test_export_waits_for_navigation_toolbar_hydration(worker, monkeypatch) -> None:
    candidate = {"selector": ".more-btn", "index": 0, "box": {"x": 100, "y": 10}}
    observations = iter(([], [], [candidate]))
    calls = []
    monkeypatch.setattr(
        worker,
        "collect_visible_more_candidates",
        lambda _page: calls.append("observe") or next(observations),
    )
    monkeypatch.setattr("costflow.integrations.lark_refresh.time.sleep", lambda _seconds: None)

    assert worker.wait_for_visible_more_candidates(object()) == [candidate]
    assert calls == ["observe", "observe", "observe"]


def test_more_button_discovery_uses_stable_lark_icon_semantics(worker) -> None:
    semantic_selector = "button:has(svg[data-icon='MoreOutlined'])"

    class _Candidate:
        def count(self):
            return 1

        def nth(self, index):
            assert index == 0
            return self

        def is_visible(self, timeout=0):
            return True

        def bounding_box(self, timeout=0):
            return {"x": 1166, "y": 19, "width": 26, "height": 27}

    class _Empty:
        def count(self):
            return 0

    class _Page:
        def locator(self, selector):
            return _Candidate() if selector == semantic_selector else _Empty()

    assert worker.collect_visible_more_candidates(_Page()) == [
        {
            "selector": semantic_selector,
            "index": 0,
            "box": {"x": 1166, "y": 19, "width": 26, "height": 27},
        }
    ]


def test_header_more_uses_bound_semantic_element_and_dom_click(worker, monkeypatch) -> None:
    calls = []

    class _Element:
        def evaluate(self, script):
            calls.append(("dom_click", script))

    class _Handle:
        def as_element(self):
            return _Element()

    class _Page:
        def evaluate_handle(self, script):
            calls.append(("semantic_lookup", "MoreOutlined" in script))
            return _Handle()

    export_item = object()
    monkeypatch.setattr(worker, "find_export_menu_item", lambda _page, timeout: export_item)
    monkeypatch.setattr(
        worker,
        "wait_for_first_visible",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(TimeoutError()),
    )
    monkeypatch.setattr("costflow.integrations.lark_refresh.time.sleep", lambda _seconds: None)

    assert worker.open_semantic_header_more_and_find_export(_Page()) == (
        True,
        export_item,
    )
    assert calls[0] == ("semantic_lookup", True)
    assert calls[1][0] == "dom_click"
    assert ".click()" in calls[1][1]


def test_website_capture_profiles_are_task_data_paths(qapp, tmp_path) -> None:
    from costflow.integrations.ramp_refresh import RampDataRefreshWorker
    from costflow.paths import chrome_profile_dir

    lark = SpeedLarkRefreshWorker(str(tmp_path))
    ramp = RampDataRefreshWorker(str(tmp_path))
    expected_root = chrome_profile_dir(str(tmp_path))

    assert lark.profile_dir == str(tmp_path / "data" / "chrome_profile" / "lark")
    assert ramp.profile_dir == str(tmp_path / "data" / "chrome_profile" / "ramp_manual")
    assert ramp.lark_link_profile_dir == str(tmp_path / "data" / "chrome_profile" / "lark")
    assert lark.profile_dir.startswith(expected_root)
    assert ramp.profile_dir.startswith(expected_root)


def test_refresh_workers_emit_language_neutral_stage_protocol(qapp, tmp_path) -> None:
    from costflow.integrations.ramp_refresh import RampDataRefreshWorker

    messages = []
    lark = SpeedLarkRefreshWorker(str(tmp_path))
    ramp = RampDataRefreshWorker(str(tmp_path))
    lark.progress.connect(messages.append)
    ramp.progress.connect(messages.append)

    lark.emit_stage_progress("fetching_latest", 5)
    ramp.emit_stage_progress("parsing_ramp_file", 70)

    assert messages == [
        "__STAGE_ID__|fetching_latest|5",
        "__STAGE_ID__|parsing_ramp_file|70",
    ]
    assert all("正在" not in message and "Fetching" not in message for message in messages)


def test_ramp_capture_uses_persistent_playwright_after_human_authentication(
    qapp, tmp_path, monkeypatch
) -> None:
    from costflow.integrations.ramp_refresh import RampDataRefreshWorker

    worker = RampDataRefreshWorker(str(tmp_path))
    context = object()
    initial_page = object()
    ready_page = object()
    calls = []
    monkeypatch.setattr(
        worker,
        "get_ramp_browser_page",
        lambda playwright: calls.append(("persistent", playwright))
        or (context, initial_page),
    )
    monkeypatch.setattr(
        worker,
        "open_ramp_transactions_page",
        lambda seen_context, page: calls.append(("open", seen_context, page))
        or ready_page,
    )
    monkeypatch.setattr(
        worker,
        "ensure_ramp_transactions_ready",
        lambda page, playwright, timeout: calls.append(
            ("wait_for_human_auth", page, playwright, timeout)
        )
        or True,
    )
    monkeypatch.setattr(
        worker,
        "click_ramp_export",
        lambda page: calls.append(("export", page)),
    )
    monkeypatch.setattr(
        worker,
        "wait_for_ramp_export_confirmation",
        lambda page: calls.append(("confirmation", page)) or True,
    )

    trigger_time = worker.trigger_ramp_export("playwright-runtime")

    assert trigger_time.tzinfo is not None
    assert calls == [
        ("persistent", "playwright-runtime"),
        ("open", context, initial_page),
        ("wait_for_human_auth", ready_page, "playwright-runtime", None),
        ("export", ready_page),
        ("confirmation", ready_page),
    ]


@pytest.mark.parametrize(
    ("worker_type", "prefix"),
    [
        (SpeedLarkRefreshWorker, "lark_export"),
        (PaymentLarkRefreshWorker, "payment_request_2026_export"),
    ],
)
def test_lark_profile_downloads_are_saved_automatically_without_os_dialog(
    qapp, tmp_path, monkeypatch, worker_type, prefix
) -> None:
    worker = worker_type(str(tmp_path), defer_import=True)
    calls = []

    class _Download:
        suggested_filename = "source export.xlsx"

        def save_as(self, path):
            calls.append(("save_as", path))
            with open(path, "wb") as output:
                output.write(b"captured-by-playwright")

    class _DownloadContext:
        def __enter__(self):
            calls.append(("expect_download_enter",))
            return self

        def __exit__(self, *_args):
            calls.append(("expect_download_exit",))
            return False

        @property
        def value(self):
            calls.append(("download_value",))
            return _Download()

    class _Page:
        def expect_download(self, *, timeout):
            calls.append(("expect_download", timeout))
            return _DownloadContext()

    monkeypatch.setattr(
        worker,
        "click_first_visible",
        lambda page, selectors, *, timeout, description: calls.append(
            ("click", page, tuple(selectors), timeout, description)
        ),
    )
    monkeypatch.setattr(
        worker,
        "normalize_downloaded_workbook",
        lambda path, *, prefix: calls.append(("normalize", path, prefix)) or path,
    )

    saved_path = worker.download_export_file(_Page(), prefix=prefix)

    assert saved_path.startswith(str(tmp_path / "data" / "downloads"))
    assert saved_path.endswith("source export.xlsx")
    assert open(saved_path, "rb").read() == b"captured-by-playwright"
    assert [call[0] for call in calls] == [
        "expect_download",
        "expect_download_enter",
        "click",
        "expect_download_exit",
        "download_value",
        "save_as",
        "normalize",
    ]
    expected_timeout = 300000 if worker_type is SpeedLarkRefreshWorker else 90000
    assert calls[0] == ("expect_download", expected_timeout)
    assert calls[-1][2] == prefix


def test_lark_profile_download_recovers_via_page_retry_once(
    qapp, tmp_path, monkeypatch
) -> None:
    worker = SpeedLarkRefreshWorker(str(tmp_path), defer_import=True)
    calls = []

    class _Download:
        suggested_filename = "all tables.xlsx"

        def save_as(self, path):
            calls.append(("save_as", path))
            with open(path, "wb") as output:
                output.write(b"retried-download")

    class _DownloadContext:
        def __init__(self, attempt):
            self.attempt = attempt

        def __enter__(self):
            calls.append(("expect_download_enter", self.attempt))
            return self

        def __exit__(self, *_args):
            calls.append(("expect_download_exit", self.attempt))
            if self.attempt == 1:
                raise TimeoutError("Lark reported download failed")
            return False

        @property
        def value(self):
            calls.append(("download_value", self.attempt))
            return _Download()

    class _Page:
        attempts = 0

        def expect_download(self, *, timeout):
            self.attempts += 1
            calls.append(("expect_download", self.attempts, timeout))
            return _DownloadContext(self.attempts)

    def click(_page, selectors, *, timeout, description):
        calls.append(("click", tuple(selectors), timeout, description))

    monkeypatch.setattr(worker, "click_first_visible", click)
    monkeypatch.setattr(
        worker,
        "normalize_downloaded_workbook",
        lambda path, *, prefix: path,
    )

    saved_path = worker.download_export_file(_Page(), prefix="lark_export")

    assert open(saved_path, "rb").read() == b"retried-download"
    assert [call for call in calls if call[0] == "expect_download"] == [
        ("expect_download", 1, 300000),
        ("expect_download", 2, 300000),
    ]
    retry_click = [call for call in calls if call[0] == "click"][1]
    assert 'text="重新下载"' in retry_click[1]
    assert retry_click[3] == "重新下载按钮"


def test_speed_all_tables_selection_does_not_depend_on_base_title(
    qapp, tmp_path, monkeypatch
) -> None:
    worker = SpeedLarkRefreshWorker(str(tmp_path))
    calls = []
    monkeypatch.setattr(
        worker,
        "open_download_range_dropdown",
        lambda page, *, download_range_table_name: calls.append(
            ("open", page, download_range_table_name)
        )
        or True,
    )
    monkeypatch.setattr(
        worker,
        "click_option_by_subtitle",
        lambda page, subtitles: calls.append(("select", page, tuple(subtitles))) or True,
    )
    monkeypatch.setattr(
        worker,
        "click_option_by_title_and_subtitle",
        lambda *_args, **_kwargs: pytest.fail("all-tables selection must not require the Base title"),
    )
    monkeypatch.setattr("costflow.integrations.lark_refresh.time.sleep", lambda _seconds: None)

    worker.select_all_tables_data_range(object(), download_range_table_name="Renamed Base")

    assert calls[0][0] == "open"
    assert calls[0][2] == "Renamed Base"
    assert calls[1] == ("select", calls[0][1], tuple(worker.ALL_TABLES_RANGE_SUBTITLES))


def test_download_range_combobox_opens_with_renamed_visible_value(qapp, tmp_path) -> None:
    worker = SpeedLarkRefreshWorker(str(tmp_path))

    class _Combobox:
        clicked = False

        def count(self):
            return 1

        def nth(self, index):
            assert index == 0
            return self

        def is_visible(self, timeout=0):
            return True

        def inner_text(self, timeout=0):
            return "Renamed Base"

        def scroll_into_view_if_needed(self, timeout=0):
            return None

        def click(self, timeout=0):
            self.clicked = True

    combobox = _Combobox()

    class _Page:
        def locator(self, selector):
            if selector == worker.SEMANTIC_DOWNLOAD_RANGE_DROPDOWN_SELECTORS[0]:
                return combobox
            raise AssertionError(f"unexpected fallback selector: {selector}")

    assert worker.open_download_range_dropdown(
        _Page(), download_range_table_name="Construction Cost Request"
    )
    assert combobox.clicked is True


def test_ramp_cloud_capture_emits_original_download_without_desktop_normalization(
    qapp, tmp_path, monkeypatch
) -> None:
    from costflow.integrations import ramp_refresh
    from costflow.integrations.ramp_refresh import RampDataRefreshWorker

    raw_export = tmp_path / "ramp-export.zip"
    raw_export.write_bytes(b"raw-ramp-export")
    worker = RampDataRefreshWorker(str(tmp_path), defer_import=True)
    stages = []
    succeeded = []
    failed = []

    class _PlaywrightContext:
        def __enter__(self):
            return object()

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(ramp_refresh, "sync_playwright", lambda: _PlaywrightContext())
    monkeypatch.setattr(worker, "trigger_ramp_export", lambda _runtime: object())
    monkeypatch.setattr(
        worker,
        "poll_ramp_download_link",
        lambda _runtime, _trigger_time: "https://example.invalid/ramp.zip",
    )
    monkeypatch.setattr(
        worker,
        "download_ramp_file",
        lambda _runtime, _download_link: str(raw_export),
    )
    monkeypatch.setattr(
        worker,
        "normalize_ramp_export_to_csv",
        lambda _path: (_ for _ in ()).throw(
            AssertionError("cloud capture must preserve the original downloaded artifact")
        ),
    )
    monkeypatch.setattr(
        ramp_refresh,
        "ingest_source_artifact_for_root",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud capture must defer authoritative import to Business API")
        ),
    )
    monkeypatch.setattr(
        worker,
        "cleanup_success_files",
        lambda: (_ for _ in ()).throw(
            AssertionError("cloud capture must retain the artifact until import confirmation")
        ),
    )
    monkeypatch.setattr(worker, "cleanup_link_exports", lambda: None)
    monkeypatch.setattr(worker, "close_lark_link_context", lambda: None)
    monkeypatch.setattr(worker, "close_ramp_context", lambda: None)
    worker.progress.connect(stages.append)
    worker.succeeded.connect(lambda target, path: succeeded.append((target, path)))
    worker.failed.connect(failed.append)

    worker.run()

    assert failed == []
    assert succeeded == [("business_api:source_transactions", str(raw_export))]
    assert worker.extracted_csv_path == ""
    assert raw_export.read_bytes() == b"raw-ramp-export"
    assert "__STAGE_ID__|preparing_cloud_preview|70" in stages
    assert "__STAGE_ID__|parsing_ramp_file|70" not in stages
    assert "__STAGE_ID__|writing_ramp_data|80" not in stages


def test_ramp_legacy_capture_keeps_csv_normalization_and_existing_import_seam(
    qapp, tmp_path, monkeypatch
) -> None:
    from costflow.integrations import ramp_refresh
    from costflow.integrations.ramp_refresh import RampDataRefreshWorker

    raw_export = tmp_path / "ramp-export.zip"
    normalized = tmp_path / "ramp-export.csv"
    raw_export.write_bytes(b"raw-ramp-export")
    normalized.write_text("header\nvalue\n", encoding="utf-8")
    worker = RampDataRefreshWorker(str(tmp_path), defer_import=False)
    calls = []
    stages = []
    succeeded = []
    failed = []

    class _PlaywrightContext:
        def __enter__(self):
            return object()

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(ramp_refresh, "sync_playwright", lambda: _PlaywrightContext())
    monkeypatch.setattr(worker, "trigger_ramp_export", lambda _runtime: object())
    monkeypatch.setattr(
        worker,
        "poll_ramp_download_link",
        lambda _runtime, _trigger_time: "https://example.invalid/ramp.zip",
    )
    monkeypatch.setattr(
        worker,
        "download_ramp_file",
        lambda _runtime, _download_link: str(raw_export),
    )
    monkeypatch.setattr(
        worker,
        "normalize_ramp_export_to_csv",
        lambda path: calls.append(("normalize", path)) or str(normalized),
    )
    monkeypatch.setattr(
        ramp_refresh,
        "ingest_source_artifact_for_root",
        lambda source_key, path, script_dir, *, import_adapter: (
            calls.append(("ingest", source_key, path, script_dir, import_adapter))
            or SimpleNamespace(ok=True, rows_imported=1, errors=[])
        ),
    )
    monkeypatch.setattr(worker, "cleanup_success_files", lambda: calls.append(("cleanup",)))
    monkeypatch.setattr(worker, "cleanup_link_exports", lambda: None)
    monkeypatch.setattr(worker, "close_lark_link_context", lambda: None)
    monkeypatch.setattr(worker, "close_ramp_context", lambda: None)
    worker.progress.connect(stages.append)
    worker.succeeded.connect(lambda target, path: succeeded.append((target, path)))
    worker.failed.connect(failed.append)

    worker.run()

    assert failed == []
    assert calls == [
        ("normalize", str(raw_export)),
        ("ingest", "ramp", str(normalized), str(tmp_path), None),
        ("cleanup",),
    ]
    assert succeeded == [("business_api:source_transactions", str(normalized))]
    assert "__STAGE_ID__|parsing_ramp_file|70" in stages
    assert "__STAGE_ID__|writing_ramp_data|80" in stages
