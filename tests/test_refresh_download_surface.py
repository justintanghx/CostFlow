"""G1/G2(owner 2026-06-23): 数据源更新失败 / 下载失败时, **真实原因**要让用户看见, 不只埋日志。

- G2: 下载异常的行状态格带真因(截断 80 字), Lark/Ramp 两路径共用同一拼装函数。
- G1: 数据源(Lark/Ramp)更新失败时, 真实失败原因进状态栏 tooltip + 弹窗 detail(不再只显「更新失败」)。
"""

from costflow.integrations.download import _status_with_cause


def test_download_status_carries_real_cause():
    # G2: 状态格带真因前缀 + 原始错误。
    msg = _status_with_cause("❌ 执行异常", RuntimeError("Lark 未登录: 浏览器连不上"))
    assert msg.startswith("❌ 执行异常: ")
    assert "Lark 未登录" in msg
    # 超长原因截断到 80 字(防状态格爆行)。
    long = _status_with_cause("❌ Ramp 执行异常", RuntimeError("x" * 500))
    assert len(long) == len("❌ Ramp 执行异常: ") + 80


def test_refresh_failures_surface_real_cause(qapp, monkeypatch):
    # G1: 全部数据源失败时, 状态栏文字=「数据源更新失败」, tooltip + 弹窗 detail 含每条真实原因。
    from PyQt6.QtWidgets import QLabel, QMessageBox, QWidget

    from costflow.app.controllers.refresh import RefreshMixin

    # conftest 只 mock 了 QDialog.exec; QMessageBox 自有 exec → 这里显式 mock 防模态阻塞。
    monkeypatch.setattr(QMessageBox, "exec", lambda self, *a, **k: 0)

    class _FakeWin(QWidget):
        def __init__(self):
            super().__init__()
            self.refresh_failures = [
                "Lark 流水: 登录失效, 浏览器自动化连不上",
                "Ramp: 网络超时",
            ]
            self.refresh_successes = []
            self.lbl_excel_status = QLabel(self)

        def refresh_active(self):
            return False

        def restore_after_refresh(self):
            pass

    win = _FakeWin()
    # 直接跑真实方法(不重写逻辑)→ 验证真因确实流到用户可见处。
    RefreshMixin.finish_combined_refresh_if_ready(win)
    tip = win.lbl_excel_status.toolTip()
    assert "登录失效" in tip  # 真因 1
    assert "网络超时" in tip  # 真因 2
    assert win.lbl_excel_status.text() == "数据源更新失败"
    win.deleteLater()


def test_refresh_partial_failure_still_surfaces_cause(qapp, monkeypatch):
    # G1: 部分成功部分失败时, 失败真因仍进 tooltip(不被「部分成功」掩盖)。
    from PyQt6.QtWidgets import QLabel, QMessageBox, QWidget

    from costflow.app.controllers.refresh import RefreshMixin

    monkeypatch.setattr(QMessageBox, "exec", lambda self, *a, **k: 0)

    class _FakeWin(QWidget):
        def __init__(self):
            super().__init__()
            self.refresh_failures = ["Ramp: 链接已失效(403)"]
            self.refresh_successes = ["Lark 流水"]
            self.lbl_excel_status = QLabel(self)

        def refresh_active(self):
            return False

        def restore_after_refresh(self):
            pass

    win = _FakeWin()
    RefreshMixin.finish_combined_refresh_if_ready(win)
    assert "链接已失效" in win.lbl_excel_status.toolTip()
    assert "部分" in win.lbl_excel_status.text()
    win.deleteLater()
