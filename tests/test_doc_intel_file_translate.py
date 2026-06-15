"""大改造III F-M6: 文件翻译核心单测(注入假 translate_fn, 不联网)。"""

from __future__ import annotations

from costflow.services.doc_intelligence.file_translate import translate_file


def test_translate_structured_csv(tmp_path):
    csv = tmp_path / "a.csv"
    csv.write_text("Hello,World\nFoo,Bar\n", encoding="utf-8")
    ft = translate_file(str(csv), translate_fn=lambda t: f"[{t}]")
    assert ft.kind == "structured"
    assert len(ft.pairs) == 2
    assert ft.pairs[0][0] == "Hello | World" and ft.pairs[0][1] == "[Hello | World]"
    assert "[Hello | World]" in ft.translated_text


def test_translate_per_line_failure_is_isolated(tmp_path):
    csv = tmp_path / "a.csv"
    csv.write_text("Hello\nWorld\n", encoding="utf-8")

    def fn(t):
        if t == "Hello":
            raise RuntimeError("boom")
        return t.upper()

    ft = translate_file(str(csv), translate_fn=fn)
    assert "翻译失败" in ft.pairs[0][1]
    assert ft.pairs[1][1] == "WORLD"


def test_translate_empty_file(tmp_path):
    csv = tmp_path / "a.csv"
    csv.write_text("\n", encoding="utf-8")
    ft = translate_file(str(csv), translate_fn=lambda t: t)
    assert ft.error and not ft.pairs
