from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST_PATH = ROOT / "docs" / "architecture" / "direct_sql_allowlist.json"
FEATURE_MAP_PATH = ROOT / "docs" / "architecture" / "feature_map.json"

PATTERNS = {
    "fetchall(": re.compile(r"fetchall\("),
    "fetchone(": re.compile(r"fetchone\("),
    "execute(": re.compile(r"execute\("),
    "self._costflow_db": re.compile(r"self\._costflow_db"),
    "Database(": re.compile(r"\bDatabase\("),
}


def _scan_boundaries() -> dict[tuple[str, str], dict[str, object]]:
    results: dict[tuple[str, str], dict[str, object]] = {}
    for base in (ROOT / "costflow" / "app", ROOT / "costflow" / "views"):
        for path in sorted(base.rglob("*.py")):
            rel_path = path.relative_to(ROOT).as_posix()
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            for pattern_name, matcher in PATTERNS.items():
                line_hints = [
                    index for index, line in enumerate(lines, start=1) if matcher.search(line)
                ]
                if line_hints:
                    results[(rel_path, pattern_name)] = {
                        "line_hints": line_hints,
                        "count": len(line_hints),
                    }
    return results


def _load_allowlist() -> list[dict]:
    with ALLOWLIST_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _feature_ids() -> set[str]:
    with FEATURE_MAP_PATH.open("r", encoding="utf-8") as handle:
        return {entry["feature_id"] for entry in json.load(handle)}


def test_allowlist_covers_current_direct_sql_baseline() -> None:
    actual = _scan_boundaries()
    allowlist = {(entry["file"], entry["pattern"]): entry for entry in _load_allowlist()}
    assert set(actual) == set(allowlist)
    for key, hit in actual.items():
        entry = allowlist[key]
        assert hit["count"] == entry["expected_hit_count"]
        assert entry["line_hint"] == hit["line_hints"][0]


def test_allowlist_entries_reference_known_features() -> None:
    feature_ids = _feature_ids()
    for entry in _load_allowlist():
        assert entry["feature_id"] in feature_ids
        assert entry["risk_level"] in {"low", "medium", "high"}
        assert str(entry["target_repository"]).strip()
        assert str(entry["planned_phase"]).strip()
