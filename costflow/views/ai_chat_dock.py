"""软件内 AI 对话框 dock(大改造III F-M1) —— 对当前视图的已结构化数据问答。

owner 决策13: 对**已结构化软件数据**问答(非闲聊)。本 dock 只管 UI(对话区 + 输入 + 发送信号);
控制层接到信号后把当前视图的结构化事实(科目汇总/预算/动态成本, 复用既有口径)+ 本地 provider 喂
``services.ai_chat.answer``, 再回填答案。模型调用走后台线程(本地慢, 不冻界面)。

纯展示 + 信号 + 后台 worker, 可 offscreen 冒烟。
"""

from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDockWidget,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)


class ChatWorker(QThread):
    """后台跑一个无参函数(通常是 ``ai_chat.answer`` 的闭包), 完成发 ``answered``。

    ``ai_chat.answer`` 自身已吞异常返回可读提示, 这里再兜一层防御。"""

    answered = pyqtSignal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            out = self._fn()
        except Exception as e:  # noqa: BLE001
            out = f"本地 AI 调用失败：{e}"
        self.answered.emit(str(out or ""))


class AIChatDock(QDockWidget):
    """对话框 dock: 上=对话记录(QTextBrowser), 下=输入框 + 发送。"""

    question_asked = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__("AI 对话框（问数据）", parent)
        self.setObjectName("ai_chat_dock")
        body = QWidget(self)
        v = QVBoxLayout(body)
        v.setContentsMargins(6, 6, 6, 6)
        self._log = QTextBrowser(body)
        self._log.setOpenExternalLinks(False)
        v.addWidget(self._log, 1)
        row = QHBoxLayout()
        self._input = QLineEdit(body)
        self._input.setPlaceholderText("问当前数据，例如：哪些科目动态成本超预算？")
        self._input.returnPressed.connect(self._on_send)
        row.addWidget(self._input, 1)
        self._btn_send = QPushButton("发送", body)
        self._btn_send.clicked.connect(self._on_send)
        row.addWidget(self._btn_send)
        v.addLayout(row)
        self.setWidget(body)
        self._busy = False
        self.append_system(
            "对当前视图的成本数据提问（纯本地 AI）。数字由软件代码算好，AI 只负责解释，不会改数。"
        )

    # ---- 对话记录 ----
    def _append(self, who: str, text: str, color: str) -> None:
        safe = (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        safe = safe.replace("\n", "<br>")
        self._log.append(f"<p style='margin:2px 0'><b style='color:{color}'>{who}：</b> {safe}</p>")

    def append_user(self, text: str) -> None:
        self._append("你", text, "#1a73e8")

    def append_assistant(self, text: str) -> None:
        self._append("AI", text, "#0b6b2f")

    def append_system(self, text: str) -> None:
        self._append("提示", text, "#9aa0a6")

    # ---- 输入 ----
    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._btn_send.setEnabled(not busy)
        self._input.setEnabled(not busy)
        if busy:
            self.append_assistant("（思考中…本地模型较慢，请稍候）")

    def _on_send(self) -> None:
        if self._busy:
            return
        q = self._input.text().strip()
        if not q:
            return
        self.append_user(q)
        self._input.clear()
        self.question_asked.emit(q)
