"""Standalone stdlib Linux mechanics only, NOT Compose lifecycle acceptance."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from image_only_controller import DockerBackend, UncertainCommandOutcome
from release_io import BoundedInputPipe
from single_lock_release import ProductionWriteLock


@unittest.skipUnless(os.name == "posix", "Linux only")
class LinuxMechanics(unittest.TestCase):
    def test_real_flock_concurrent_refusal_and_release(self):
        with tempfile.TemporaryDirectory(prefix="costflow-lock-test-") as directory:
            lock = Path(directory) / "lock"
            lock.write_bytes(b"")
            script = (
                "import sys;sys.path.insert(0,sys.argv[1]);from single_lock_release import ProductionWriteLock;"
                "\nwith ProductionWriteLock(sys.argv[2]): print('owned')"
            )
            argv = [
                sys.executable,
                "-B",
                "-c",
                script,
                str(Path(__file__).resolve().parents[2] / "scripts"),
                str(lock),
            ]
            with ProductionWriteLock(lock) as owner:
                owner.assert_owned()
                result = subprocess.run(argv, capture_output=True, timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"BlockingIOError", result.stderr)
            result = subprocess.run(argv, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0)

    def test_real_pipe_eof_and_bounded_wait(self):
        reader, writer = os.pipe()
        try:
            os.write(writer, b"fixed")
            os.close(writer)
            writer = None
            stream = BoundedInputPipe(datetime.now(UTC) + timedelta(seconds=1), fd=reader)
            self.assertEqual(stream.read(5), b"fixed")
            self.assertEqual(stream.read(1), b"")
        finally:
            os.close(reader)
            if writer is not None:
                os.close(writer)
        reader, writer = os.pipe()
        try:
            stream = BoundedInputPipe(datetime.now(UTC) + timedelta(seconds=0.05), fd=reader)
            with self.assertRaises(RuntimeError):
                stream.read(1)
        finally:
            os.close(reader)
            os.close(writer)

    def test_real_group_timeout_is_uncertain_not_rollback(self):
        backend = DockerBackend.__new__(DockerBackend)
        backend.lock_owner = SimpleNamespace(assert_owned=lambda: None)
        backend.plan = {
            "transaction_deadline": (datetime.now(UTC) + timedelta(seconds=30)).isoformat()
        }
        with self.assertRaises(UncertainCommandOutcome):
            backend.run([sys.executable, "-B", "-c", "import time;time.sleep(10)"], timeout=0.05)

    def test_nested_process_group_is_not_running_after_timeout(self):
        backend = DockerBackend.__new__(DockerBackend)
        backend.lock_owner = SimpleNamespace(assert_owned=lambda: None)
        backend.plan = {
            "transaction_deadline": (datetime.now(UTC) + timedelta(seconds=30)).isoformat()
        }
        with tempfile.TemporaryDirectory(prefix="costflow-process-tree-") as directory:
            record = Path(directory) / "pids.json"
            script = (
                "import json,os,subprocess,sys,time;"
                "child=subprocess.Popen([sys.executable,'-B','-c','import time;time.sleep(20)']);"
                "open(sys.argv[1],'w').write(json.dumps([os.getpid(),child.pid]));time.sleep(20)"
            )
            with self.assertRaises(UncertainCommandOutcome):
                backend.run([sys.executable, "-B", "-c", script, str(record)], timeout=0.5)
            self.assertTrue(record.exists(), "Child/grandchild startup was not observed")
            pids = json.loads(record.read_text())
            self.assertEqual(len(set(pids)), 2)

            def running(pid):
                try:
                    state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
                except FileNotFoundError:
                    return False
                return state not in ("Z", "X")

            until = time.monotonic() + 3
            while any(running(pid) for pid in pids) and time.monotonic() < until:
                time.sleep(0.02)
            self.assertFalse(
                any(running(pid) for pid in pids), "Process-group descendant still running"
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
