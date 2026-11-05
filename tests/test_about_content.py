"""「软件信息」中英内容及实际弹窗的软件版本接线。"""

import pytest

from costflow import about_content as ac

pytestmark = pytest.mark.unit


def test_zh_en_same_structure():
    """中英两版结构必须对齐: 同样的 key、同样数量的能力块与版本行。"""
    assert set(ac.ZH.keys()) == set(ac.EN.keys())
    assert len(ac.ZH["features"]) == len(ac.EN["features"]) == 7
    # 版本行: 中英数量必须一致, 且为连续的 V0..Vn。每次发版只增不减, 故不写死上限
    # (避免每加一个版本都要改测试 → CI 误红), 仍守住「中英对齐 + 编号连续」两条结构铁律。
    zh_vers = [v for v, _ in ac.ZH["history"]]
    en_vers = [v for v, _ in ac.EN["history"]]
    assert len(zh_vers) == len(en_vers)
    assert len(zh_vers) >= 27  # 下限兜底(V0..V26 起步), 防误删整段版本史
    assert zh_vers == en_vers == [f"V{i}" for i in range(len(zh_vers))]


def test_html_zh_is_compact_product_information():
    html = ac.about_html(is_english=False, version_label="next-version")
    for text in ("CostFlow X", "版本 next-version",
                 "专注于美国加州住宅开发与建造的项目成本管理。",
                 "整合项目预算、合同、审批及付款数据，支持动态成本追踪、多维度分析与成本核对。",
                 "© 2026 汤怀鑫 · Cost工作室。保留所有权利。"):
        assert text in html
    assert "<table" not in html


def test_html_en_is_compact_product_information():
    html = ac.about_html(is_english=True, version_label="next-version")
    for text in ("CostFlow X", "Version next-version",
                 "Cost management for California residential development and construction.",
                 "Integrates project budgets, contracts, approvals, and payments to support cost tracking, multidimensional analysis, and reconciliation.",
                 "© 2026 Huaixin Tang · Cost Studio. All rights reserved."):
        assert text in html
    assert "<table" not in html


def test_html_zh_and_en_differ():
    assert ac.about_html(False) != ac.about_html(True)


def test_version_label_is_reflected():
    assert "V99" in ac.about_html(is_english=False, version_label="V99")
    assert "V99" in ac.about_html(is_english=True, version_label="V99")


def test_html_escapes_ampersand():
    # APP_NAME/内容里若含 & 必须转义, 不破坏 HTML。
    html = ac.about_html(False)
    assert "&amp;" in html or "&" not in ac.APP_NAME


@pytest.mark.ui
@pytest.mark.parametrize("version", [None, "99.7.3-about-probe"])
def test_shipping_about_reads_the_current_package_version(qapp, monkeypatch, version):
    from PyQt6.QtWidgets import QDialog, QTextBrowser, QWidget

    import costflow
    from costflow.app.main_window import MainWindow

    if version is not None:
        monkeypatch.setattr(costflow, "__version__", version)
    displayed = []

    def inspect_dialog(dialog):
        displayed.append(dialog.findChild(QTextBrowser).toPlainText())
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", inspect_dialog)
    parent = QWidget()
    try:
        MainWindow.show_about(parent)
        assert len(displayed) == 1
        assert costflow.__version__ in displayed[0]
    finally:
        parent.close()
        parent.deleteLater()
        qapp.processEvents()
