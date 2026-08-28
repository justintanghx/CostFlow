"""「软件信息」中英内容(costflow.about_content)单测 —— 纯函数, 无 Qt 依赖。"""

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
    html = ac.about_html(is_english=False, version_label="V26")
    assert "CostFlow_X" in html
    assert "汤怀鑫" in html
    assert "V26" in html
    assert "整理、分析和查看项目成本" in html
    assert "开发者：汤怀鑫" in html
    assert "版本演进" not in html
    assert "<table" not in html


def test_html_en_is_compact_product_information():
    html = ac.about_html(is_english=True, version_label="V26")
    assert "CostFlow_X" in html
    assert "汤怀鑫" in html  # 创建人不翻译
    assert "Organize, analyze, and review project costs" in html
    assert "Developer: 汤怀鑫" in html
    assert "All rights reserved." in html
    assert "保留所有权利" not in html
    assert "Version History" not in html


def test_html_zh_and_en_differ():
    assert ac.about_html(False) != ac.about_html(True)


def test_version_label_is_reflected():
    assert "V99" in ac.about_html(is_english=False, version_label="V99")
    assert "V99" in ac.about_html(is_english=True, version_label="V99")


def test_html_escapes_ampersand():
    # APP_NAME/内容里若含 & 必须转义, 不破坏 HTML。
    html = ac.about_html(False)
    assert "&amp;" in html or "&" not in ac.APP_NAME
