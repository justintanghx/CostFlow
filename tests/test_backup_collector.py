"""Pure local unit tests: no Docker, database, network or child programs."""

import hashlib
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from backup_collector import BackupCollector, CollectionError, StreamRunner, canonical_hash

SPEC = {"example": ["revision", "value"]}
CONFIG = {"container": "db-test", "user": "postgres", "database": "postgres"}
DATA = b"COPY public.example (revision, value) FROM stdin;\n0\tx\n\\.\n-- PostgreSQL database dump complete\n"
FACTS = {"database": "postgres", "server_version": "15.8", "system_identifier": "12345"}


class FakeRunner:
    def __init__(self, payload=DATA, error=False, mutate=None):
        self.payload, self.error, self.mutate = payload, error, mutate
        self.calls = []

    def run(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.error:
            raise RuntimeError("SECRET diagnostic")
        return json.dumps(FACTS).encode() if "psql" in argv else b""

    def stream(self, argv, feed, **kwargs):
        self.calls.append((argv, kwargs))
        for line in self.payload.splitlines(keepends=True):
            feed(line)
        if self.mutate:
            self.mutate()
        if self.error:
            raise RuntimeError("SECRET diagnostic")


class CollectorTests(unittest.TestCase):
    def test_table_specific_row_limit_preserves_other_table_and_global_bounds(self):
        from copy_extract import Extractor

        def feed_rows(extractor, table, count):
            extractor.feed(f"COPY public.{table} (revision) FROM stdin;\n".encode())
            for _ in range(count):
                extractor.feed(b"1\n")
            extractor.feed(b"\\.\n")

        spec = {"publications": ["revision"], "heads": ["revision"]}
        def collector(total):
            return Extractor(spec, max_rows=1, max_hash_bytes=total,
                             table_row_limits={"publications": 2})

        good = collector(96)
        feed_rows(good, "publications", 2)
        feed_rows(good, "heads", 1)
        self.assertEqual(good.finish(False)["publications"]["count"], 2)
        for table, count, total in (("heads", 2, 96), ("publications", 3, 96),
                                    ("publications", 2, 32)):
            with self.subTest(table=table, count=count, total=total):
                with self.assertRaisesRegex(ValueError, "row_or_hash_memory_limit"):
                    feed_rows(collector(total), table, count)

    def test_scoped_snapshot_publication_budget_is_specific_to_reviewed_projection(self):
        from backup_collector import projection_extractor

        columns = {
            "business_change_events": (
                "event_sequence event_id org_id scope_key revision_scope revision content_hash is_deleted delivery_sequence previous_scope_sequence"
            ).split(),
            "business_dependency_revisions": (
                "org_id scope_key revision input_revision"
            ).split(),
            "business_project_financial_heads": (
                "org_id project_id financial_revision"
            ).split(),
            "business_project_financial_publications": (
                "org_id output_revision project_id financial_revision input_hash presentation_hash"
            ).split(),
            "business_project_financial_seals": (
                "org_id input_hash input_proof"
            ).split(),
            "business_project_financial_versions": (
                "org_id project_id financial_revision values input_proof input_hash content_hash"
            ).split(),
            "business_project_rollup_outputs": (
                "output_revision job_id job_type project_ids row_count content_hash storage_schema content_hash_schema"
            ).split(),
            "business_revisions": (
                "entity_key revision revision_scope entity_type entity_id field_key current_value content_hash"
            ).split(),
            "business_source_snapshot_manifests": (
                "source_key revision content_hash row_count source_batch_id hash_schema"
            ).split(),
        }
        table = "business_project_financial_publications"
        reader = projection_extractor(columns)
        self.assertEqual(reader.table_row_limits, {table: 1_572_864})
        self.assertEqual((reader.max_rows, reader.max_hash_bytes, reader.max_line),
                         (500_000, 64 * 1024**2, 32 * 1024**2))
        self.assertEqual(projection_extractor({table: columns[table]}).table_row_limits, {})

    def test_sorted_digest_includes_unsorted_duplicate_rows(self):
        from copy_extract import Extractor

        data = (b"COPY public.example (revision, value) FROM stdin;\n"
                b"3\tz\n1\ta\n3\tz\n\\.\n-- PostgreSQL database dump complete\n")
        reader = Extractor(SPEC)
        for line in data.splitlines(keepends=True):
            reader.feed(line)
        digests = [hashlib.sha256(row).digest() for row in (b'["3","z"]', b'["1","a"]', b'["3","z"]')]
        expected = hashlib.sha256(b"".join(sorted(digests))).hexdigest()
        result = reader.finish()
        self.assertEqual(result["example"]["sorted_rows_sha256"], expected)
        self.assertEqual(result["example"]["count"], 3)
        self.assertEqual(reader.finish(), result)

    def test_live_one_transaction_and_identity(self):
        runner = FakeRunner(json.dumps(FACTS).encode() + b"\n" + DATA)
        result = BackupCollector(CONFIG, runner).live_projection(SPEC)
        self.assertEqual(result["database"], FACTS)
        self.assertEqual(result["projection"]["example"]["numeric_bounds"], {"revision": [0, 0]})
        sql = runner.calls[0][1]["input"].decode()
        self.assertEqual(sql.count("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;"), 1)
        self.assertEqual(sql.count("ROLLBACK;"), 1)
        self.assertNotIn("COMMIT;", sql)
        self.assertIn("pg_control_system()", sql)
        self.assertEqual(
            result["selected_state_sha256"],
            canonical_hash({"spec": SPEC, "tables": result["projection"]}),
        )

    def test_identity_actual_output(self):
        self.assertEqual(BackupCollector(CONFIG, FakeRunner()).read_database_identity(), FACTS)

    def test_invalid_spec_before_execution(self):
        runner = FakeRunner()
        for spec in ({}, {"x; DROP TABLE x": ["x"]}, {"x": ["a", "a"]}, {"x": ["bad'quote"]}):
            with self.assertRaises(CollectionError):
                BackupCollector(CONFIG, runner).live_projection(spec)
        self.assertEqual(runner.calls, [])

    def test_live_truncation_nonzero_identity_and_secrets(self):
        for payload, error in (
            (json.dumps(FACTS).encode() + b"\n" + DATA[:-10], False),
            (json.dumps(FACTS).encode() + b"\n" + DATA, True),
            (b'{"system_identifier":"arbitrary"}\n' + DATA, False),
        ):
            with self.assertRaises(CollectionError) as caught:
                BackupCollector(CONFIG, FakeRunner(payload, error)).live_projection(SPEC)
            self.assertNotIn("SECRET", str(caught.exception))

    def test_archive_hash_metadata_and_selected_projection(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.zst"
            path.write_bytes(b"synthetic archive")
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            runner = FakeRunner()
            result = BackupCollector(CONFIG, runner).verify_archive(path, sha, SPEC)
            self.assertEqual(result["sha256"], sha)
            self.assertEqual(result["metadata_before"], result["metadata_after"])
            self.assertEqual(result["projection"]["example"]["count"], 1)
            self.assertIn("--test", runner.calls[0][0])
            self.assertIn("--file=-", runner.calls[1][0])
            self.assertNotIn("-d", runner.calls[1][0])
            self.assertIn("producer", runner.calls[1][1])
            with self.assertRaises(CollectionError):
                BackupCollector(CONFIG, runner).verify_archive(path, "0" * 64, SPEC)

            def mutate():
                return path.write_bytes(b"changed")

            with self.assertRaises(CollectionError):
                BackupCollector(CONFIG, FakeRunner(mutate=mutate)).verify_archive(path, sha, SPEC)

    def test_file_identity_accepts_different_path_stat_ctime_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.zst"
            path.write_bytes(b"synthetic archive")
            with path.open("rb") as handle:
                descriptor = os.fstat(handle.fileno())
            # Windows Python 3.14 can expose creation time through stat but
            # change time through fstat. The file and its descriptor are stable.
            path_stat = SimpleNamespace(
                **{name: getattr(descriptor, name) for name in (
                    "st_size", "st_ino", "st_mtime_ns", "st_dev", "st_mode"
                )},
                st_ctime_ns=descriptor.st_ctime_ns - 1,
            )
            with patch("backup_collector.os.stat", return_value=path_stat):
                metadata, digest = BackupCollector._file_identity(path, time.monotonic() + 5)
            self.assertEqual(metadata["ctime_ns"], descriptor.st_ctime_ns)
            self.assertEqual(digest, hashlib.sha256(b"synthetic archive").hexdigest())

    def test_file_identity_rejects_descriptor_metadata_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.zst"
            path.write_bytes(b"synthetic archive")
            with path.open("rb") as handle:
                original = os.fstat(handle.fileno())
            fields = ("st_size", "st_ino", "st_mtime_ns", "st_ctime_ns", "st_dev")
            for field in fields:
                for phase in ("hashed_handle", "named_path"):
                    with self.subTest(field=field, phase=phase):
                        values = {name: getattr(original, name) for name in (*fields, "st_mode")}
                        values[field] += 1
                        changed = SimpleNamespace(**values)
                        observations = (
                            [original, changed] if phase == "hashed_handle"
                            else [original, original, changed]
                        )
                        with (
                            patch("backup_collector.os.fstat", side_effect=observations),
                            patch("backup_collector.os.open", return_value=12345) as reopen,
                            patch("backup_collector.os.close") as close,
                            self.assertRaisesRegex(CollectionError, "^archive_changed$"),
                        ):
                            BackupCollector._file_identity(path, time.monotonic() + 5)
                        if phase == "named_path":
                            reopen.assert_called_once()
                            close.assert_called_once_with(12345)
                        else:
                            reopen.assert_not_called()
                            close.assert_not_called()

    def test_file_identity_reopened_descriptor_is_closed_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.zst"
            path.write_bytes(b"synthetic archive")
            with path.open("rb") as handle:
                original = os.fstat(handle.fileno())
            for point in ("open", "fstat"):
                with self.subTest(point=point):
                    with (
                        patch("backup_collector.os.fstat", side_effect=[
                            original, original, OSError("SECRET descriptor failure")
                        ]),
                        patch("backup_collector.os.open", return_value=12345,
                              side_effect=OSError("SECRET path failure") if point == "open" else None),
                        patch("backup_collector.os.close") as close,
                        self.assertRaisesRegex(CollectionError, "^archive_read_failed$"),
                    ):
                        BackupCollector(CONFIG, FakeRunner()).verify_archive(
                            path, hashlib.sha256(b"synthetic archive").hexdigest(), SPEC
                        )
                    if point == "fstat":
                        close.assert_called_once_with(12345)
                    else:
                        close.assert_not_called()

    def test_file_identity_rejects_nonregular_reopened_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.zst"
            path.write_bytes(b"synthetic archive")
            with path.open("rb") as handle:
                original = os.fstat(handle.fileno())
            replacement = SimpleNamespace(st_mode=stat.S_IFIFO)
            with (
                patch("backup_collector.os.fstat", side_effect=[original, original, replacement]),
                patch("backup_collector.os.open", return_value=12345) as reopen,
                patch("backup_collector.os.close") as close,
                self.assertRaisesRegex(CollectionError, "^archive_changed$"),
            ):
                BackupCollector._file_identity(path, time.monotonic() + 5)
            flags = reopen.call_args.args[1]
            self.assertEqual(flags & os.O_WRONLY, 0)
            self.assertEqual(flags & os.O_RDWR, 0)
            for flag in ("O_NONBLOCK",):
                if hasattr(os, flag):
                    self.assertEqual(flags & getattr(os, flag), getattr(os, flag))
            close.assert_called_once_with(12345)

    def test_config_rejects_unbounded_timeout(self):
        for timeout in (0, -1, float("inf"), float("nan"), 1801, True):
            with self.assertRaises(CollectionError):
                BackupCollector(dict(CONFIG, timeout_seconds=timeout))


class FakeProcess:
    def __init__(self, data=b"", code=0):
        self.stdout = io.BytesIO(data)
        self.stdin = io.BytesIO()
        self.stderr = None
        self.returncode = None
        self.code = code
        self.pid = 123456

    def wait(self, timeout=None):
        self.returncode = self.code
        return self.code

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


class StreamRunnerTests(unittest.TestCase):
    def test_full_producer_drained_and_all_exits_checked(self):
        for producer_code, consumer_code in ((0, 0), (1, 0), (0, 3)):
            producer = FakeProcess(b"remaining archive bytes", producer_code)
            consumer = FakeProcess(DATA, consumer_code)
            seen = []
            with patch(
                "backup_collector.subprocess.Popen", side_effect=[producer, consumer]
            ) as popen:
                if producer_code or consumer_code:
                    with self.assertRaises(CollectionError):
                        StreamRunner().stream(
                            ["consumer"], seen.append, producer=["producer"], timeout=1
                        )
                else:
                    StreamRunner().stream(
                        ["consumer"], seen.append, producer=["producer"], timeout=1
                    )
                self.assertEqual(popen.call_count, 2)
                self.assertFalse(popen.call_args.kwargs["shell"])
                self.assertEqual(consumer.returncode, consumer_code)
                self.assertEqual(producer.returncode, producer_code)
                self.assertEqual(b"".join(seen), DATA)

    def test_timeout_kills_client_and_redacts(self):
        child = FakeProcess()
        with (
            patch("backup_collector.subprocess.Popen", return_value=child),
            patch("backup_collector.threading.Thread.start"),
            patch("backup_collector.threading.Event.wait", return_value=False),
            patch("backup_collector.os.killpg", create=True),
        ):
            with self.assertRaisesRegex(CollectionError, "stream_timeout"):
                StreamRunner().stream(["SECRET argument"], lambda line: None, timeout=1)

    def test_parser_failure_never_accepts_partial_result(self):
        child = FakeProcess(DATA)

        def reject(line):
            raise ValueError("SECRET row")

        with (
            patch("backup_collector.subprocess.Popen", return_value=child),
            patch("backup_collector.os.killpg", create=True),
        ):
            with self.assertRaisesRegex(CollectionError, "stream_parse_or_io_failed"):
                StreamRunner().stream(["consumer"], reject, timeout=1)

    def test_spawn_failure_redacted(self):
        with patch("backup_collector.subprocess.Popen", side_effect=OSError("SECRET")):
            with self.assertRaises(CollectionError) as error:
                StreamRunner().run(["SECRET"])
            self.assertNotIn("SECRET", str(error.exception))


if __name__ == "__main__":
    unittest.main()
