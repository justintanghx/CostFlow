"""「软件信息」中英内容(costflow.about_content)单测 —— 纯函数, 无 Qt 依赖。"""

from costflow import about_content as ac


def test_zh_en_same_structure():
    """中英两版结构必须对齐: 同样的 key、同样数量的能力块与版本行。"""
    assert set(ac.ZH.keys()) == set(ac.EN.keys())
    assert len(ac.ZH["features"]) == len(ac.EN["features"]) == 7
    assert len(ac.ZH["history"]) == len(ac.EN["history"]) == 27  # V0..V26
    # 版本号序列一致(V0..V26)。
    zh_vers = [v for v, _ in ac.ZH["history"]]
    en_vers = [v for v, _ in ac.EN["history"]]
    assert zh_vers == en_vers == [f"V{i}" for i in range(27)]


def test_html_zh_has_key_content():
    html = ac.about_html(is_english=False, version_label="V26")
    assert "CostFlow_X" in html
    assert "汤怀鑫" in html
    assert "V26" in html
    assert "解决的问题" in html
    assert "核心能力" in html
    assert "版本演进" in html
    assert "<table" in html  # 版本史以表格呈现
    assert "V0" in html and "V26" in html


def test_html_en_has_key_content():
    html = ac.about_html(is_english=True, version_label="V26")
    assert "CostFlow_X" in html
    assert "汤怀鑫" in html  # 创建人不翻译
    assert "The Problem" in html
    assert "Core Capabilities" in html
    assert "Version History" in html
    assert "Cost data is scattered" in html


def test_html_zh_and_en_differ():
    assert ac.about_html(False) != ac.about_html(True)


def test_version_label_is_reflected():
    assert "V99" in ac.about_html(is_english=False, version_label="V99")
    assert "V99" in ac.about_html(is_english=True, version_label="V99")


def test_html_escapes_ampersand():
    # APP_NAME/内容里若含 & 必须转义, 不破坏 HTML。
    html = ac.about_html(False)
    assert "&amp;" in html or "&" not in ac.APP_NAME
