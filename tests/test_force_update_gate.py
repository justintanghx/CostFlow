"""强制更新闸守卫(owner 2026-06-23): 版本过旧→强制更新, 但**带只读兜底, 绝不锁死**。

owner 选定「强制更新才能进, 带只读兜底」。这些测试钉死兜底: 任何更新不可行的情形(非打包运行/
无可用更新包/更新失败)都退回只读(_costflow_readonly_reason 被设), 绝不把用户彻底挡在数据外。
打包态真正弹「立即更新/退出」模态无法在无头测试里点, 但「永不锁死」这条红线在此被验证。
"""

from __future__ import annotations


class _Info:
    """伪 UpdateInfo: 版本过旧(supported=False)。"""

    def __init__(self, *, url="http://srv/CostFlow-9.9.9.zip", sha256="a" * 64):
        self.current_version = "2.0.0"
        self.min_supported_version = "9.9.9"
        self.latest_version = "9.9.9"
        self.url = url
        self.sha256 = sha256
        self.supported = False
        self.available = True
        self.notes = ""


def test_force_gate_not_frozen_falls_back_readonly(main_window):
    """非打包(测试)运行无法换码 → 强制更新闸退回只读, 不锁死。"""
    window = main_window
    window._costflow_readonly_reason = None
    window._v2_force_update_or_readonly(_Info())
    assert window._costflow_readonly_reason is not None  # 进入只读 = 没被锁死在外


def test_force_gate_no_package_falls_back_readonly(main_window):
    """清单没给可用更新包(无 url/sha)→ 退回只读, 不锁死。"""
    window = main_window
    window._costflow_readonly_reason = None
    window._v2_force_update_or_readonly(_Info(url="", sha256=""))
    assert window._costflow_readonly_reason is not None


def test_on_update_check_not_supported_routes_to_gate(main_window):
    """_v2_on_update_check 收到 supported=False → 走强制更新闸 → (测试态)退回只读。"""
    window = main_window
    window._costflow_readonly_reason = None
    window._v2_on_update_check(_Info())
    assert window._costflow_readonly_reason is not None


def test_supported_version_not_readonly(main_window):
    """版本受支持(supported=True)→ 绝不进只读。"""

    class _Ok:
        current_version = "2.1.4"
        min_supported_version = ""
        latest_version = "2.1.4"
        url = ""
        sha256 = ""
        supported = True
        available = False
        notes = ""

    window = main_window
    window._costflow_readonly_reason = None
    window._v2_on_update_check(_Ok())
    assert window._costflow_readonly_reason is None  # 受支持版本不该被锁只读


def test_enter_readonly_helper_sets_reason(main_window):
    """_v2_enter_readonly_old_version 设置只读原因。"""
    window = main_window
    window._costflow_readonly_reason = None
    window._v2_enter_readonly_old_version("2.0.0", "2.1.4")
    assert "2.0.0" in window._costflow_readonly_reason
    assert "2.1.4" in window._costflow_readonly_reason


def test_readonly_title_and_reason_retranslate_from_structured_state(main_window, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    window = main_window
    window._v2_enter_readonly_old_version("2.0.0", "2.1.4")
    assert "只读" in window.windowTitle()
    set_language("en")
    try:
        window._v2_retranslate_ui()
        assert "Read-only" in window.windowTitle()
        assert window._costflow_readonly_reason == (
            "Current version: 2.0.0; the server requires at least 2.1.4."
        )
    finally:
        set_language(previous_language)
        window._v2_retranslate_ui()
