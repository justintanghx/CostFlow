from __future__ import annotations

import sqlite3
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from costflow.services import project_restore


@pytest.mark.parametrize(
    "directory_name",
    ["normal", "#snapshot", "%23snapshot", "with space", "快照", "#%23 snapshot 快照"],
    ids=["normal", "fragment", "percent", "space", "unicode", "combined"],
)
def test_snapshot_path_preserves_content_readonly_and_cleanup(
    tmp_path, monkeypatch, directory_name
):
    source = tmp_path / "source.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE snapshot_marker (value TEXT NOT NULL)")
        conn.execute("INSERT INTO snapshot_marker VALUES ('original snapshot')")
    conn.close()
    original_db = source.read_bytes()
    archive = tmp_path / "cache_20260101_000000.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.write(source, arcname="costflow.db")
    original_archive = archive.read_bytes()

    extraction_root = tmp_path / directory_name
    extraction_root.mkdir()
    real_mkdtemp = project_restore.tempfile.mkdtemp

    def make_extraction_dir(**kwargs):
        return real_mkdtemp(dir=extraction_root, **kwargs)

    monkeypatch.setattr(project_restore.tempfile, "mkdtemp", make_extraction_dir)
    snapshot, extracted_path = project_restore.open_snapshot_db(str(archive))
    extracted = Path(extracted_path)
    try:
        assert extracted.parent.parent == extraction_root
        assert snapshot.execute("SELECT value FROM snapshot_marker").fetchone()["value"] == (
            "original snapshot"
        )
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            snapshot.execute("UPDATE snapshot_marker SET value='overwritten'")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            snapshot.execute("CREATE TABLE forbidden_write (value TEXT)")
        assert extracted.read_bytes() == original_db
        assert source.read_bytes() == original_db
        assert archive.read_bytes() == original_archive
    finally:
        project_restore.close_snapshot_db(snapshot, extracted_path)

    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        snapshot.execute("SELECT value FROM snapshot_marker")
    assert not extracted.exists()
    assert not extracted.parent.exists()
    assert list(extraction_root.iterdir()) == []
    assert source.read_bytes() == original_db
    assert archive.read_bytes() == original_archive


@pytest.mark.parametrize(
    "directory",
    [r"\\snapshot-host.invalid\share\restore", r"\\snapshot-host.invalid\share\#%23 快照"],
    ids=["unc-normal", "unc-reserved"],
)
def test_snapshot_unc_uri_parser_without_network(tmp_path, monkeypatch, directory):
    """Exercise the real SQLite URI parser in memory, never access the UNC share."""
    archive = tmp_path / "cache_20260101_000000.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("costflow.db", b"URI parser probe only")

    monkeypatch.setattr(project_restore.tempfile, "mkdtemp", lambda **kwargs: directory)
    extractions = []

    def record_extract(self, member, path):
        extractions.append((member, path))

    monkeypatch.setattr(zipfile.ZipFile, "extract", record_extract)
    real_connect = sqlite3.connect
    opened_paths = []

    def open_memory_only(database_uri, **kwargs):
        parsed = urlsplit(database_uri)
        assert kwargs == {"uri": True}
        assert parsed.query == "mode=ro"
        assert parsed.fragment == ""
        # Only the access mode changes for this parser probe. No filesystem or
        # network operation can occur because SQLite receives mode=memory.
        memory_uri = database_uri.rsplit("?", 1)[0] + "?mode=memory"
        connection = real_connect(memory_uri, uri=True)
        try:
            assert parsed.netloc == ""
            assert connection.execute("PRAGMA database_list").fetchone()[2] == ""
        except BaseException:
            connection.close()
            raise
        opened_paths.append(unquote(parsed.path))
        return connection

    monkeypatch.setattr(project_restore.sqlite3, "connect", open_memory_only)
    snapshot, extracted_path = project_restore.open_snapshot_db(str(archive))
    try:
        assert snapshot.execute("SELECT 1").fetchone()[0] == 1
        assert opened_paths == [extracted_path]
        assert extractions == [("costflow.db", directory)]
    finally:
        snapshot.close()
