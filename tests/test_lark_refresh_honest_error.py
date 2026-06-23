"""G1(owner 2026-06-23): Lark 更新失败时报**真因**, 别把"连不上飞书"误判成"找不到更多按钮/页面改版/无权限"。

复现背景: 网络/代理连不上飞书 Base 时, 页面只是空白转圈、最终落到 chrome-error。原 wait_for_bitable_ready
仅凭"URL 命中"就误判为就绪 → 接着去找"更多"按钮找不到 → 报误导信息。这里钉住修好的行为。
"""

import pytest

from costflow.constants import LARK_BASE_ID
from costflow.integrations.lark_refresh import (
    LarkLoginRequiredError,
    LarkPageUnreachableError,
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
