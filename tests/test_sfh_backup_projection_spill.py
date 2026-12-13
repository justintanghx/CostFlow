import hashlib
import json
import time

import pytest

from scripts.copy_extract import Extractor, SpillExtractor

SPEC = {"example": ["revision", "value"]}
HEADER = b"COPY public.example (value, revision) FROM stdin;\n"
END = (b"\\.\n", b"-- PostgreSQL database dump complete\n")


def consume(extractor, rows):
    extractor.feed(HEADER)
    for row in rows:
        extractor.feed(row)
    for marker in END:
        extractor.feed(marker)
    return extractor.finish()


def spill(tmp_path, **overrides):
    options = {
        "directory": tmp_path,
        "max_spill_bytes": 100 * 1024**2,
        "check_space": lambda size: None,
        "deadline": time.monotonic() + 150,
    }
    return SpillExtractor(SPEC, **(options | overrides))


def test_exact_multiset_and_metadata_equivalence(tmp_path, monkeypatch):
    monkeypatch.setattr(SpillExtractor, "RUN_ROWS", 2)
    rows = [b"alpha\t7\n", b"\\N\t-2\n", b"\\t\\x61\t7\n", b"\t9\n", b"alpha\t7\n"]
    original = consume(Extractor(SPEC), rows)
    with spill(tmp_path, max_spill_bytes=1024) as collector:
        assert consume(collector, rows[::-1]) == original
        assert collector.peak_run_count == 3
    with spill(tmp_path, max_spill_bytes=1024) as collector:
        changed = consume(collector, rows[:-1] + [b"bravo\t7\n"])
    assert original["example"]["count"] == changed["example"]["count"] == 5
    assert original["example"]["numeric_bounds"] == changed["example"]["numeric_bounds"] == {"revision": [-2, 9]}
    assert original["example"]["sorted_rows_sha256"] != changed["example"]["sorted_rows_sha256"]
    assert not list(tmp_path.iterdir())


def test_exact_digest_above_both_legacy_limits(tmp_path):
    # Smallest single-run exercise that crosses the 64 MiB hash limit.
    count = 2 * 1024**2 + 1
    rows = iter((b"same\t7\n", b"\\N\t-2\n"))
    values = ((["7", "same"], (count + 1) // 2), (["-2", None], count // 2))
    hashes = sorted((hashlib.sha256(json.dumps(row, separators=(",", ":")).encode()).digest(), n)
                    for row, n in values)
    expected = hashlib.sha256()
    for digest, n in hashes:
        repeats, tail = divmod(n, 16384)
        for _ in range(repeats):
            expected.update(digest * 16384)
        expected.update(digest * tail)
    import itertools

    with spill(tmp_path) as collector:
        observed = consume(collector, itertools.islice(itertools.cycle(rows), count))
        assert collector.peak_spill_bytes >= count * 32
    assert observed == {"example": {
        "columns": SPEC["example"], "count": count, "numeric_bounds": {"revision": [-2, 7]},
        "sorted_rows_sha256": expected.hexdigest(),
    }}


@pytest.mark.parametrize(("problem", "reason"), [
    ("truncated", "truncated_copy"),
    ("bad_format", "column_count_mismatch"),
    ("missing_column", "required_column_missing"),
    ("budget", "digest_spill_limit"),
    ("deadline", "digest_sort_deadline"),
])
def test_spill_collector_fails_closed(tmp_path, monkeypatch, problem, reason):
    monkeypatch.setattr(SpillExtractor, "RUN_ROWS", 1)
    with spill(tmp_path, max_spill_bytes=32) as collector:
        with pytest.raises(ValueError, match=reason):
            if problem == "missing_column":
                collector.feed(b"COPY public.example (revision) FROM stdin;\n")
            else:
                collector.feed(HEADER)
                if problem == "deadline":
                    collector.deadline = time.monotonic() - 1
                collector.feed(b"x\t7\n")
                if problem == "truncated":
                    collector.finish()
                elif problem == "bad_format":
                    collector.feed(b"missing delimiter\n")
                elif problem == "budget":
                    collector.feed(b"x\t7\n")
    assert not list(tmp_path.iterdir())


def test_copy_escapes_match_legacy_canonical_row():
    # Escaped null marker as text, plain tab/newline and both numeric encodings.
    raw = br"before\\N\tline\n\141\x62\vafter" + b"\t7\n"
    observed = consume(Extractor(SPEC), [raw])["example"]["sorted_rows_sha256"]
    canonical = json.dumps(["7", "before\\N\tline\nab\vafter"], ensure_ascii=False, separators=(",", ":"))
    row_hash = hashlib.sha256(canonical.encode()).digest()
    assert observed == hashlib.sha256(row_hash).hexdigest()


@pytest.mark.parametrize("mirror", [True, False])
def test_sfh_daily_export_requires_independent_content(monkeypatch, mirror):
    from datetime import UTC, datetime
    from pathlib import Path
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import release_io
    from sfh_release_binding import OPERATION

    source = Path("/opt/costflow/backups/hourly/costflow-test.dump.zst")
    now = datetime(2026, 12, 14, 1, 10, tzinfo=UTC)
    meta = SimpleNamespace(st_mtime_ns=10, st_mtime=now.timestamp(), st_size=1234)
    original_stat, original_resolve = Path.stat, Path.resolve

    def path_stat(path, *args, **kwargs):
        return meta if path == source else original_stat(path, *args, **kwargs)

    def resolve(path, *args, **kwargs):
        return path if path == source else original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "glob", lambda *_: [source])
    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(Path, "stat", path_stat)
    monkeypatch.setattr(release_io, "stable_file", lambda _: ("a" * 64, meta))
    secondary = {
        "target_sha256": "t", "kind": "export", "reference": "independent-daily.sql.zst",
        "sha256": ("a" if mirror else "b") * 64,
    }
    monkeypatch.setattr(release_io, "bound_document", lambda _: secondary)
    io = release_io.LocalReleaseIO.__new__(release_io.LocalReleaseIO)
    io.plan = {"operation": OPERATION, "required_state_sha256": "state"}
    io.owner, io.guard, io.clock = object(), lambda *_: None, lambda: now
    io.target = lambda *_, **__: "t"
    io.refs = {"secondary_backup": {}}
    io.spec = {"example": ["revision"]}
    io.baseline = {"projection": {}}
    io.completion = {
        "backup": {"path": str(source), "sha256": "a" * 64},
        "selected_state_sha256": "state",
    }
    io.backup = SimpleNamespace(timeout=600, live_projection=lambda _: {
        "database": {}, "projection": {}, "selected_state_sha256": "state",
        "snapshot_started_at": now.isoformat(),
    })
    if mirror:
        with pytest.raises(RuntimeError, match="cannot be the hourly mirror"):
            io.backup_evidence()
    else:
        assert io.backup_evidence()[0]["daily_secondary"] == secondary
