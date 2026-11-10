"""Pure local unit tests: no Docker, database, network or child programs."""

import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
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
