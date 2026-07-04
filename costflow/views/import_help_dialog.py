"""Per-file-type import format documentation (Phase 16).

A two-pane dialog that maps each importable file type (Speed Lark / Ramp /
Payment Lark / Project / Budget / Scope explanation) to the column/sheet
contract the parser expects. Acts as the single source of truth for
"导入文件的格式说明" entries in the top toolbar.

The text payload is plain Chinese so the dialog renders fine without rich
text. Long bullet lists are kept terse — users typically scan rather than
read.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QSplitter, QTextBrowser, QVBoxLayout, QWidget,
)


HELP_CONTENT = [
    (
        "Speed Lark",
        "工作表名：<b>Lark&amp;Ramp_total</b><br>"
        "列顺序（前 21 列固定，参考 costflow/schema.py）：<br>"
        "<ol>"
        "<li>A 列：流程类型（Speed Request 1/2/3、Payment - …、Ramp 等）</li>"
        "<li>B 列：Request No. — <b>不能为空或 0</b>，前 8 位用作时间筛选</li>"
        "<li>C 列：Status — 必须是 Approved / Recalled / Rejected / Under Review</li>"
        "<li>D 列：流程描述 PROJECT</li>"
        "<li>E 列：是否有附件（是/否/yes/no）</li>"
        "<li>F 列：URL（用于下载，可双击打开）</li>"
        "<li>G 列：附件数量</li>"
        "<li>H 列：Reason for payment</li>"
        "<li>I 列：Details</li>"
        "<li>J 列：流程描述 Cost Code</li>"
        "<li>K 列：软件分析 Cost Code（可空 — 程序会从 J 列回填）</li>"
        "<li>L 列：付款人</li>"
        "<li>M 列：收款人</li>"
        "<li>N 列：Amount</li>"
        "<li>O 列：流程拆分 Amount</li>"
        "<li>P 列：软件拆分 Amount</li>"
        "<li>Q / R 列：D / FG 门牌号缓存（可隐藏，不可删除）</li>"
        "<li>S 列：流程描述项目地址</li>"
        "<li>T 列：软件分析项目地址</li>"
        "<li>U 列：流程拆分行</li>"
        "<li>V 列：拆分金额依据</li>"
        "<li>W 列：备注</li>"
        "</ol>"
        "若 Request No. 为空或为 0，<b>该行将被跳过</b>（不计入总数）。<br>"
        "前端只允许写回软件分析 Cost Code、软件分析项目地址、软件拆分 Amount 和备注；"
        "流程描述、付款信息、状态编号、D/FG 门牌号缓存均保持只读。",
    ),
    (
        "Ramp",
        "来源：<b>Ramp 后台导出的 CSV / ZIP</b><br>"
        "至少包含以下列：Transaction ID（用作 Request No.）、Date、Amount、Vendor、Memo。<br>"
        "若使用 ZIP，程序会自动解包并合并所有 CSV。<br>"
        "导入后并入 <code>Lark&amp;Ramp_total</code> 的 Ramp 行，状态恒为 Ramp。",
    ),
    (
        "Payment Lark",
        "工作表名：<b>Payment Request 2026</b><br>"
        "列结构与 Speed Lark 相同（参考 schema.py），但 A 列流程类型必须以 \"Payment\" 开头。<br>"
        "导入后会被合并到 <code>Lark&amp;Ramp_total</code>。",
    ),
    (
        "Project",
        "工作表名：<b>Project</b><br>"
        "列：<br>"
        "<ul>"
        "<li>Project ID（显示编号，例如 ALR-0001）</li>"
        "<li>Name（项目名称 / 地址）</li>"
        "<li>Parent ID（如果是子项目，填母项目的 Project ID 显示编号；否则留空）</li>"
        "<li>是否母项目（是/否）</li>"
        "</ul>"
        "项目识别和筛选以 Name 为业务身份；Project ID 只作显示编号和父子结构辅助。母项目可一键展开/折叠子项目。",
    ),
    (
        "Budget 文件",
        "Excel 文件，至少包含以下列（列名变体支持）：<br>"
        "<table border='1' cellspacing='0' cellpadding='4' width='100%'>"
        "<tr><th>识别字段</th><th>支持列名</th></tr>"
        "<tr><td>Cost Code</td><td>cost_code / Cost Code / 科目代码 / Code</td></tr>"
        "<tr><td>预算清单项</td><td>item / budget item / 清单项 / 预算清单项</td></tr>"
        "<tr><td>清单说明</td><td>description / desc / 清单说明 / 说明</td></tr>"
        "<tr><td>工程量</td><td>quantity / qty / 数量 / Quantity</td></tr>"
        "<tr><td>单位</td><td>unit / 单位 / Unit</td></tr>"
        "<tr><td>单价</td><td>unit_price / rate / 单价</td></tr>"
        "<tr><td>预算金额</td><td>budget / 总价 / 预算金额</td></tr>"
        "<tr><td>预算备注</td><td>remark / note / 备注 / 预算备注</td></tr>"
        "</table>"
        "<br>若识别失败，程序会弹出列匹配对话框让你手动指定。",
    ),
    (
        "科目释义文件",
        "文件名：<b>Explanation of Scope 中英文.xlsx</b>（放在程序目录下）<br>"
        "列：<br>"
        "<ul>"
        "<li>Code — 科目代码（如 01-00-0000）</li>"
        "<li>Description — 英文描述</li>"
        "<li>Scope_EN — 详细英文说明</li>"
        "<li>科目释义 — 中文释义</li>"
        "</ul>"
        "右键单元格 → \"显示科目详细解释\" 时会弹出对应行的内容。",
    ),
]


class ImportHelpDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        from costflow.services.i18n import label as _lbl  # 条28

        self.setWindowTitle(_lbl("导入文件格式说明"))
        self.resize(900, 600)
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)

        intro = QLabel(
            "下面列出每种可导入文件的格式要求。选择左侧条目查看详细说明。"
        )
        intro.setStyleSheet("color:#555;padding:4px;")
        outer.addWidget(intro)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        outer.addWidget(splitter, 1)

        # Left — list of categories
        self.list = QListWidget(splitter)
        for title, _ in HELP_CONTENT:
            QListWidgetItem(title, self.list)
        self.list.setMinimumWidth(140)
        self.list.currentRowChanged.connect(self._on_row_changed)
        splitter.addWidget(self.list)

        # Right — long-form help
        self.viewer = QTextBrowser(splitter)
        self.viewer.setOpenExternalLinks(True)
        splitter.addWidget(self.viewer)

        splitter.setSizes([180, 720])

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        btns.rejected.connect(self.reject)
        btns.accepted.connect(self.accept)
        outer.addWidget(btns)

        # Pick the first row.
        if self.list.count() > 0:
            self.list.setCurrentRow(0)

    def _on_row_changed(self, row: int) -> None:
        if 0 <= row < len(HELP_CONTENT):
            self.viewer.setHtml(HELP_CONTENT[row][1])
