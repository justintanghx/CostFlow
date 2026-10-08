"""Standard-library tests runnable on native CPython 3.10 and project Python.

Every writable path is a disposable synthetic fixture. Host preflight, actual
OrcaTerm, production data and authenticated remote operations are not qualified.
"""

import ast
import contextlib
import fcntl
import hashlib
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import ops_backup_metadata_delivery_v3 as delivery
from scripts import ops_backup_metadata_v3 as probe

REPO = Path(__file__).resolve().parents[1]
SOURCE = (REPO / "scripts/ops_backup_metadata_v3.py").read_bytes()
TEMPLATE = (REPO / "scripts/ops_backup_metadata_delivery_v3.py").read_bytes()
PACKAGE = delivery.package(SOURCE, TEMPLATE)
SECRET = "SYNTHETIC-DO-NOT-RETURN-CREDENTIAL-OR-DUMP"


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="costflow-delivery-test-")
        self.root = Path(self.temp.name)
        self.root.chmod(0o700)
        (self.root / "run").mkdir(mode=0o700)
        (self.root / "tmp").mkdir(mode=0o1777)
        (self.root / "tmp").chmod(0o1777)
        self.upload = self.root / "tmp" / delivery.UPLOAD_NAME
        self.upload.write_bytes(PACKAGE)
        self.upload.chmod(0o600)
        self.signature = delivery.identity(self.upload.stat())
        self.view = probe.LocalView(str(self.root), owners={os.getuid()})
        self.owned = delivery.TemporaryFiles(self.signature, self.view, str(self.root))
        self.directory = self.root / delivery.DIRECTORY.lstrip("/")
        self.network = mock.patch.object(
            socket, "socket", side_effect=AssertionError("network forbidden")
        )
        self.network.start()
        self.payload = mock.patch.object(delivery, "PROBE_SOURCE", SOURCE)
        self.payload.start()
        self.signals = {name: signal.getsignal(name) for name in (signal.SIGTERM, signal.SIGALRM)}

    def tearDown(self):
        self.network.stop()
        self.payload.stop()
        signal.setitimer(signal.ITIMER_REAL, 0)
        for name, previous in self.signals.items():
            signal.signal(name, previous)
        self.temp.cleanup()

    def test_package_preserves_exact_source_bytes(self):
        namespace = {"__name__": "synthetic_package", "__file__": "synthetic.py"}
        exec(compile(PACKAGE, "synthetic.py", "exec"), namespace)
        self.assertEqual(namespace["PROBE_SOURCE"], SOURCE)
        self.assertEqual(hashlib.sha256(SOURCE).hexdigest(), delivery.PROBE_SHA256)
        self.assertLess(len(PACKAGE), 65536)
        ast.parse(PACKAGE, feature_version=(3, 10))

    def test_owner_packet_exact_bindings_and_no_unresolved_technical_fields(self):
        scope = json.loads((REPO / "docs/ops_backup_metadata_owner_v3.scope.json").read_text())
        self.assertTrue(scope["technical_scope_ready_for_owner_approval"])
        self.assertFalse(scope["owner_handoff_ready"])
        self.assertEqual(scope["library_delivery"]["state"], "not_saved")
        self.assertFalse(scope["execution_approved"])
        self.assertFalse(scope["server_operation_performed"])
        self.assertEqual(scope["runtime"]["sha256"], delivery.PINS["/usr/bin/python3.10"])
        self.assertEqual(scope["action_window"]["attempts"], 1)
        self.assertEqual(scope["action_window"]["automatic_retries"], 0)
        for field in ("immutable_probe", "program", "launcher", "instructions"):
            record = scope[field]
            payload = (REPO / record["repository_path"]).read_bytes()
            self.assertEqual(len(payload), record["bytes"])
            self.assertEqual(hashlib.sha256(payload).hexdigest(), record["sha256"])
        self.assertEqual((REPO / scope["program"]["repository_path"]).read_bytes(), PACKAGE)
        command = delivery.launcher(PACKAGE)
        text = (REPO / scope["instructions"]["repository_path"]).read_text()
        chunks = [part.split("```", 1)[0].encode() for part in text.split("```sh\n")[1:]]
        self.assertEqual(len(chunks), 2)
        self.assertEqual(b"".join(chunks), command)
        self.assertTrue(all(len(chunk) <= 900 for chunk in chunks))

        def complete(value):
            self.assertIsNotNone(value)
            if isinstance(value, dict):
                for item in value.values():
                    complete(item)
            elif isinstance(value, list):
                for item in value:
                    complete(item)

        complete(scope)

    def test_packaging_rejects_modified_probe(self):
        with self.assertRaisesRegex(delivery.DeliveryError, "immutable_probe_mismatch"):
            delivery.package(SOURCE + b"\n", TEMPLATE)

    def test_empty_repository_payload_is_inert(self):
        with mock.patch.object(delivery, "PROBE_SOURCE", b""):
            with self.assertRaisesRegex(delivery.DeliveryError, "immutable_probe_mismatch"):
                delivery.probe_module()

    def test_bad_template_is_rejected(self):
        with self.assertRaisesRegex(delivery.DeliveryError, "delivery_template_invalid"):
            delivery.package(SOURCE, b"no marker")

    def test_launcher_is_bounded_and_source_bound(self):
        command = delivery.launcher(PACKAGE)
        self.assertLess(len(command), 1800)
        self.assertIn(hashlib.sha256(PACKAGE).hexdigest().encode(), command)
        self.assertIn(str(len(PACKAGE)).encode(), command)
        self.assertIn(b"os.O_NOFOLLOW|os.O_NONBLOCK", command)
        self.assertIn(b"fcntl.F_SEAL_WRITE", command)
        self.assertIn(b"--kill-after=3s 55s", command)
        self.assertNotIn(b"curl", command)
        program = command.decode().split("\n", 1)[1].rsplit("CF_LOCAL\n", 1)[0]
        ast.parse(program, feature_version=(3, 10))

    def test_actual_launcher_snapshot_and_seals_without_host_entry(self):
        program = delivery.launcher(PACKAGE).decode().split("\n", 1)[1].rsplit("CF_LOCAL\n", 1)[0]
        program = program.replace(delivery.UPLOAD, str(self.upload))
        # Production command bytes stay fixed. This child substitutes only the
        # fixture upload and a terminal exec observer, never the host guard.
        observer = (
            "import os,fcntl,json,hashlib\n"
            "if not hasattr(os,'memfd_create'):\n"
            " import ctypes\n"
            " os.MFD_ALLOW_SEALING=2\n"
            " os.memfd_create=lambda n,f:ctypes.CDLL(None).memfd_create(n.encode(),f)\n"
            "for n,v in {'F_ADD_SEALS':1033,'F_GET_SEALS':1034,'F_SEAL_SEAL':1,'F_SEAL_SHRINK':2,'F_SEAL_GROW':4,'F_SEAL_WRITE':8}.items():\n"
            " if not hasattr(fcntl,n):setattr(fcntl,n,v)\n"
            "def observe(path,args,env):\n"
            " assert path=='/usr/bin/python3.10' and args[1:4]==['-I','-S','-B']\n"
            " assert env=={'LANG':'C','LC_ALL':'C'}\n"
            " for name in args[-2:]:assert fcntl.fcntl(int(name.rsplit('/',1)[1]),fcntl.F_GET_SEALS)==15\n"
            " payload=os.pread(int(args[-2].rsplit('/',1)[1]),65537,0)\n"
            f" assert hashlib.sha256(payload).hexdigest()=='{hashlib.sha256(PACKAGE).hexdigest()}'\n"
            f" assert json.loads(os.pread(int(args[-1].rsplit('/',1)[1]),513,0))=={self.signature!r}\n"
            " print('sealed-snapshot-ok');raise SystemExit(0)\n"
            "os.execve=observe\n"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", observer + program],
            capture_output=True,
            text=True,
            env={},
            timeout=10,
            check=True,
        )
        self.assertEqual(result.stdout.strip(), "sealed-snapshot-ok")
        self.assertEqual(result.stderr, "")
        self.assertTrue(self.upload.exists())
        self.assertFalse(self.directory.exists())

    def test_repository_entry_blocks_before_actions(self):
        self.assertEqual(delivery.entry_error(), "sealed_console_launch_required")
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", delivery.__file__],
            capture_output=True,
            text=True,
            env={},
            timeout=10,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["error"], "sealed_console_launch_required")
        self.assertEqual(result.stderr, "")

    def test_actual_sealed_descriptors_cannot_change(self):
        # The retained 3.13 interpreter omits the Python wrapper. Exercise the
        # same real Linux syscall through libc there; native 3.10 uses os directly.
        if hasattr(os, "memfd_create"):
            fd = os.memfd_create("synthetic-seal", os.MFD_ALLOW_SEALING)
        else:
            import ctypes

            fd = ctypes.CDLL(None, use_errno=True).memfd_create(b"synthetic-seal", 2)
        # Linux uapi values, also checked against the native 3.10 wrappers.
        for name, value in {
            "F_ADD_SEALS": 1033,
            "F_GET_SEALS": 1034,
            "F_SEAL_SEAL": 1,
            "F_SEAL_SHRINK": 2,
            "F_SEAL_GROW": 4,
            "F_SEAL_WRITE": 8,
        }.items():
            if hasattr(fcntl, name):
                self.assertEqual(getattr(fcntl, name), value)
            else:
                patch = mock.patch.object(fcntl, name, value, create=True)
                patch.start()
                self.addCleanup(patch.stop)
        self.assertGreaterEqual(fd, 0)
        try:
            os.write(fd, b"synthetic")
            with self.assertRaises(delivery.DeliveryError):
                delivery.sealed(fd)
            flags = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
            fcntl.fcntl(fd, fcntl.F_ADD_SEALS, flags)
            delivery.sealed(fd)
            with self.assertRaises(OSError):
                os.write(fd, b"replacement")
        finally:
            os.close(fd)

    def test_stage_and_retire_only_exact_owned_paths(self):
        sentinel = self.root / "run/old-owner-file"
        sentinel.write_text(SECRET)
        self.owned.stage()
        staged = self.directory / "probe.py"
        self.assertEqual(staged.read_bytes(), SOURCE)
        self.assertEqual(staged.stat().st_mode & 0o777, 0o400)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.assertTrue(self.upload.exists())
        self.assertTrue(self.owned.retire())
        self.assertFalse(self.directory.exists())
        self.assertEqual(sentinel.read_text(), SECRET)

    def test_existing_directory_is_preserved(self):
        self.directory.mkdir()
        old = self.directory / "owner-file"
        old.write_text(SECRET)
        with self.assertRaisesRegex(delivery.DeliveryError, "temporary_path_collision"):
            self.owned.stage()
        self.assertTrue(self.owned.retire())
        self.assertEqual(old.read_text(), SECRET)
        self.assertTrue(self.upload.exists())

    def test_existing_symlink_is_preserved(self):
        self.directory.symlink_to(self.root / "tmp", target_is_directory=True)
        with self.assertRaisesRegex(delivery.DeliveryError, "temporary_path_collision"):
            self.owned.stage()
        self.assertTrue(self.owned.retire())
        self.assertTrue(self.directory.is_symlink())
        self.assertTrue(self.upload.exists())

    def test_changed_upload_stops_and_is_preserved(self):
        self.upload.write_bytes(b"owner replacement")
        with self.assertRaisesRegex(delivery.DeliveryError, "uploaded_file_changed"):
            self.owned.stage()
        self.assertTrue(self.owned.retire())
        self.assertEqual(self.upload.read_bytes(), b"owner replacement")
        self.assertFalse(self.directory.exists())

    def test_upload_symlink_stops_and_is_preserved(self):
        self.upload.unlink()
        self.upload.symlink_to(self.root / "run")
        with self.assertRaisesRegex(delivery.DeliveryError, "uploaded_file_changed"):
            self.owned.stage()
        self.assertTrue(self.owned.retire())
        self.assertTrue(self.upload.is_symlink())

    def test_replaced_probe_is_never_removed(self):
        self.owned.stage()
        staged = self.directory / "probe.py"
        staged.unlink()
        staged.write_text(SECRET)
        self.assertFalse(self.owned.retire())
        self.assertEqual(staged.read_text(), SECRET)

    def test_unexpected_directory_contents_are_never_removed(self):
        self.owned.stage()
        extra = self.directory / "owner-added"
        extra.write_text(SECRET)
        self.assertFalse(self.owned.retire())
        self.assertEqual(extra.read_text(), SECRET)
        self.assertTrue(self.directory.exists())

    def test_replaced_directory_is_never_removed(self):
        self.owned.stage()
        old = self.directory.with_name(self.directory.name + "-fixture-original")
        self.directory.rename(old)
        self.directory.mkdir()
        self.assertFalse(self.owned.retire())
        self.assertTrue(self.directory.exists())
        self.assertTrue(old.exists())
        self.assertTrue((old / "probe.py").exists())

    def test_preserved_upload_is_not_a_technical_one_shot_lock(self):
        self.owned.stage()
        self.assertTrue(self.owned.retire())
        repeated = delivery.TemporaryFiles(self.signature, self.view, str(self.root))
        repeated.stage()
        self.assertTrue(repeated.retire())
        self.assertTrue(self.upload.exists())
        self.assertEqual(repeated.cleanup["upload"], "preserved_fresh_upload")

    def test_concurrent_replacement_after_stat_is_preserved(self):
        original = os.stat
        replaced = False

        def replace_after_stat(path, *args, **kwargs):
            nonlocal replaced
            value = original(path, *args, **kwargs)
            if path == delivery.UPLOAD_NAME and not replaced:
                replaced = True
                self.upload.unlink()
                self.upload.write_text(SECRET)
            return value

        with mock.patch.object(delivery.os, "stat", side_effect=replace_after_stat):
            self.owned.stage()
        self.assertTrue(self.owned.retire())
        self.assertEqual(self.upload.read_text(), SECRET)
        self.assertEqual(self.owned.cleanup["upload"], "preserved_fresh_upload")

    def test_partial_source_write_is_cleaned(self):
        with mock.patch.object(
            delivery.os, "write", side_effect=OSError("private synthetic failure")
        ):
            with self.assertRaises(OSError):
                self.owned.stage()
        self.assertTrue(self.owned.retire())
        self.assertFalse(self.directory.exists())
        self.assertTrue(self.upload.exists())

    def test_real_bounded_binary_hash(self):
        path = self.root / "run/tool"
        path.write_bytes(b"synthetic executable")
        path.chmod(0o700)
        self.assertEqual(
            delivery.binary_hash(self.view, "/run/tool"),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )

    def test_binary_symlink_is_rejected(self):
        (self.root / "run/tool").symlink_to(self.upload)
        with self.assertRaisesRegex(delivery.DeliveryError, "host_binary_unavailable"):
            delivery.binary_hash(self.view, "/run/tool")

    def child(self, program):
        return mock.patch.object(
            delivery, "ARGV", (sys.executable, "-I", "-S", "-B", "-c", program)
        )

    def test_real_child_receipt_is_captured_once(self):
        with self.child(
            'print(\'{"schema":"costflow.local_backup_metadata.v3","status":"partial_observation"}\')'
        ):
            self.assertEqual(delivery.run_probe()["status"], "partial_observation")

    def test_real_child_output_overflow_is_stopped(self):
        with self.child('print("x"*20000)'):
            with self.assertRaisesRegex(delivery.DeliveryError, "probe_output_limit"):
                delivery.run_probe()

    def test_real_child_stderr_is_not_exposed(self):
        with self.child('import sys;sys.stderr.write("' + SECRET + '")'):
            with self.assertRaisesRegex(delivery.DeliveryError, "probe_stderr_blocked") as raised:
                delivery.run_probe()
        self.assertNotIn(SECRET, str(raised.exception))

    def test_blocked_child_fixed_receipt_is_retained(self):
        command = 'print(\'{"schema":"costflow.local_backup_metadata.v3","status":"blocked","error":"input_limit_exceeded"}\');raise SystemExit(1)'
        with self.child(command):
            with self.assertRaisesRegex(delivery.DeliveryError, "local_probe_blocked") as raised:
                delivery.run_probe()
        self.assertEqual(raised.exception.probe["error"], "input_limit_exceeded")

    def test_invalid_child_json_is_not_returned(self):
        with self.child('print("' + SECRET + '")'):
            with self.assertRaisesRegex(delivery.DeliveryError, "probe_receipt_invalid"):
                delivery.run_probe()

    def test_ownership_diagnostics_include_only_numeric_identity(self):
        info = self.upload.stat()
        for code, category in (
            ("uploaded_file_owner_not_allowed", "uploaded_source"),
            ("ubuntu_home_invalid", "ubuntu_home"),
            ("trusted_sticky_tmp_required", "temporary_paths"),
        ):
            with self.subTest(code=code):
                error = delivery.DeliveryError(code, info, {os.getuid()})
                self.assertEqual(error.diagnostic["path_category"], category)
                self.assertEqual(error.diagnostic["observed"]["uid"], os.getuid())
                self.assertEqual(error.diagnostic["observed"]["mode"], "0600")
                self.assertNotIn(str(self.root), json.dumps(error.diagnostic))

    def test_embedded_probe_permission_error_survives_delivery_receipt(self):
        module = delivery.probe_module()
        failure = module["ProbeError"](
            "unsafe_ownership_or_mode",
            stage="rclone_config",
            category="rclone_config",
            reason="private_group_or_other_access",
            info=self.upload.stat(),
            owners={os.getuid()},
        )
        output = io.StringIO()
        with (
            mock.patch.object(delivery, "runtime_limits"),
            mock.patch.object(delivery.os, "umask"),
            mock.patch.object(delivery, "preflight", side_effect=failure),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(delivery.main(), 1)
        record = json.loads(output.getvalue())
        self.assertEqual(record["error"], "unsafe_ownership_or_mode")
        self.assertEqual(record["diagnostic"], failure.diagnostic)
        self.assertTrue(self.upload.exists())

    def test_blocked_child_actionable_diagnostic_is_retained(self):
        payload = {
            "schema": probe.SCHEMA,
            "status": "blocked",
            "error": "unsafe_ownership_or_mode",
            "diagnostic": {
                "stage": "rclone_config",
                "path_category": "rclone_config",
                "reason": "private_group_or_other_access",
            },
        }
        with self.child("print(" + repr(json.dumps(payload)) + ");raise SystemExit(1)"):
            with self.assertRaises(delivery.DeliveryError) as raised:
                delivery.run_probe()
        self.assertEqual(raised.exception.probe, payload)

    def test_launcher_invalid_mode_reports_safe_stage_and_observed_identity(self):
        program = delivery.launcher(PACKAGE).decode().split("\n", 1)[1].rsplit("CF_LOCAL\n", 1)[0]
        program = program.replace(delivery.UPLOAD, str(self.upload))
        self.upload.chmod(0o666)
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", program],
            capture_output=True,
            text=True,
            env={},
            timeout=10,
        )
        self.assertEqual(result.returncode, 1)
        record = json.loads(result.stdout)
        self.assertEqual(record["diagnostic"]["stage"], "launcher")
        self.assertEqual(record["diagnostic"]["observed"]["mode"], "0666")
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertTrue(self.upload.exists())

    def test_synthetic_core_under_actual_kernel_limits(self):
        # A native subprocess applies limits without altering the test runner.
        (self.root / "opt/costflow").mkdir(mode=0o700, parents=True)
        script = self.root / "opt/costflow/backup.sh"
        script.write_text("RCLONE_REMOTE=onedrive:costflow-backups\nTOKEN=" + SECRET + "\n")
        script.chmod(0o600)
        command = (
            "import runpy,sys,os,json,resource\n"
            "p=runpy.run_path(sys.argv[1],run_name='synthetic_only')\n"
            "p['_resource_limits']()\n"
            "assert resource.getrlimit(resource.RLIMIT_AS)==(134217728,134217728)\n"
            "assert resource.getrlimit(resource.RLIMIT_CPU)==(5,5)\n"
            "v=p['LocalView'](sys.argv[2],owners={os.getuid()})\n"
            "r=p['collect'](v)\n"
            "assert not r['scope']['runtime_preflight_verified']\n"
            "print(json.dumps(r,separators=(',',':')))\n"
        )
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                "-c",
                command,
                str(REPO / "scripts/ops_backup_metadata_v3.py"),
                str(self.root),
            ],
            capture_output=True,
            text=True,
            env={},
            timeout=10,
            check=True,
        )
        self.assertNotIn(SECRET, result.stdout)
        self.assertEqual(result.stderr, "")
        self.assertEqual(
            sum(
                row["status"] == "observed_content_metadata"
                for row in json.loads(result.stdout)["scripts"]
            ),
            1,
        )

    def test_delivery_limits_allow_only_bounded_source_staging(self):
        command = (
            "import runpy,sys,resource\n"
            "d=runpy.run_path(sys.argv[1],run_name='synthetic_only')\n"
            "d['runtime_limits']()\n"
            "assert resource.getrlimit(resource.RLIMIT_AS)==(134217728,134217728)\n"
            "assert resource.getrlimit(resource.RLIMIT_CPU)==(8,8)\n"
            "assert resource.getrlimit(resource.RLIMIT_NOFILE)==(48,48)\n"
            "assert resource.getrlimit(resource.RLIMIT_CORE)==(0,0)\n"
            "assert resource.getrlimit(resource.RLIMIT_FSIZE)==(65536,65536)\n"
            "with open(sys.argv[2],'wb') as f:f.write(b'x'*41755)\n"
            "print('delivery-limits-ok')\n"
        )
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                "-c",
                command,
                str(REPO / "scripts/ops_backup_metadata_delivery_v3.py"),
                str(self.root / "bounded-source"),
            ],
            capture_output=True,
            text=True,
            env={},
            timeout=10,
            check=True,
        )
        self.assertEqual(result.stdout.strip(), "delivery-limits-ok")

    def test_driver_main_single_synthetic_child_and_cleanup(self):
        output = io.StringIO()
        owned_type = delivery.TemporaryFiles
        command = 'print(\'{"schema":"costflow.local_backup_metadata.v3","status":"partial_observation"}\')'
        with (
            mock.patch.object(delivery, "runtime_limits"),
            mock.patch.object(delivery.os, "umask"),
            mock.patch.object(delivery, "preflight", return_value=(self.signature, self.view)),
            mock.patch.object(
                delivery,
                "TemporaryFiles",
                side_effect=lambda sig, view: owned_type(sig, view, str(self.root)),
            ),
            self.child(command),
            mock.patch.object(delivery.subprocess, "Popen", wraps=subprocess.Popen) as start,
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(delivery.main(), 0)
            self.assertEqual(start.call_count, 1)
        record = json.loads(output.getvalue())
        self.assertEqual(record["status"], "partial_observation")
        self.assertEqual(record["cleanup"]["probe"], "removed_owned_file")
        self.assertFalse(self.directory.exists())
        self.assertTrue(self.upload.exists())


if __name__ == "__main__":
    unittest.main()
