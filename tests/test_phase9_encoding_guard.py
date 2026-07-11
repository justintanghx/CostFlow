from pathlib import Path

import scripts.phase9_encoding_guard as guard


def test_encoding_guard_accepts_utf8_python(tmp_path: Path):
    path = tmp_path / "ok.py"
    path.write_text("x = 'ok'\n", encoding="utf-8")

    assert guard.check_paths(tmp_path, [path]) == []


def test_encoding_guard_rejects_broken_python(tmp_path: Path):
    path = tmp_path / "broken.py"
    path.write_text("x = 'unterminated\n", encoding="utf-8")

    issues = guard.check_paths(tmp_path, [path])

    assert len(issues) == 1
    assert issues[0].kind == "compile"


def test_encoding_guard_rejects_utf16_style_rewrite(tmp_path: Path):
    path = tmp_path / "bad.py"
    path.write_bytes("x = 1\n".encode("utf-16"))

    issues = guard.check_paths(tmp_path, [path])

    assert len(issues) == 1
    assert issues[0].kind == "encoding"


def test_encoding_guard_rejects_utf8_mojibake(tmp_path: Path):
    path = tmp_path / "bad.md"
    path.write_text("bad marker: \u9225?feature\n", encoding="utf-8")

    issues = guard.check_paths(tmp_path, [path])

    assert len(issues) == 1
    assert issues[0].kind == "mojibake"


def test_discover_all_text_files_includes_agents_contract(tmp_path: Path):
    agents = tmp_path / "AGENTS.md"
    agents.write_text("# contract\n", encoding="utf-8")

    paths = guard.discover_all_text_files(tmp_path)

    assert agents.resolve() in paths
