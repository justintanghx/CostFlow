"""Local-only identity, redaction and owned-process budget contracts."""

import hashlib
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "scripts/ops_onedrive_local_identity.py"


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.module = runpy.run_path(str(TEMPLATE), run_name="offline_identity_tests")
        self.g = self.module["support"].__globals__
        self.g["SUPPORT_SOURCE"] = (ROOT / "scripts/ops_backup_metadata_v3.py").read_bytes()
        self.support = self.module["support"]()

    def test_selected_binding_is_hashed_and_credentials_discarded(self):
        text = """[unrelated]
drive_id = private-other-drive
token = OTHER_SECRET
[onedrive]
type = onedrive
drive_id = private-selected-drive
drive_type = personal
token = {\"access_token\":\"ACCESS_SECRET\",\"refresh_token\":\"REFRESH_SECRET\"}
client_secret = CLIENT_SECRET
root_folder_id = private-root-id
"""
        result = self.module["config_metadata"](text)
        rendered = json.dumps(result)
        for forbidden in (
            "private-selected-drive",
            "private-other-drive",
            "private-root-id",
            "ACCESS_SECRET",
            "REFRESH_SECRET",
            "CLIENT_SECRET",
            "OTHER_SECRET",
        ):
            self.assertNotIn(forbidden, rendered)
        self.assertEqual(
            result["drive_id_sha256"], hashlib.sha256(b"private-selected-drive").hexdigest()
        )
        self.assertEqual(result["drive_type"], "personal")
        self.assertEqual(result["region"], "global")
        self.assertTrue(result["override_presence"]["client_secret"])
        self.assertFalse(result["token_fields_decoded"])

    def test_duplicate_selected_alias_or_binding_is_ambiguous(self):
        for text in (
            "[onedrive]\ntype = onedrive\n[onedrive]\n",
            "[onedrive]\ndrive_id = one\ndrive_id = two\n",
        ):
            with self.subTest(text=text):
                result = self.module["config_metadata"](text)
                self.assertEqual(result["status"], "ambiguous")
                self.assertIsNone(result["drive_id_sha256"])

    def test_malformed_section_cannot_leak_adjacent_binding(self):
        result = self.module["config_metadata"](
            "[onedrive]\ntype=onedrive\n[other] bad\ndrive_id=adjacent\n"
        )
        self.assertEqual(result["status"], "ambiguous")
        self.assertIsNone(result["drive_id_sha256"])

    def test_override_values_are_presence_only(self):
        result = self.module["config_metadata"](
            "[onedrive]\ntype=onedrive\nauth_url=https://private.invalid/AUTH_SECRET\ntoken_url=https://private.invalid/TOKEN_SECRET\naccess_scopes=PRIVATE_SCOPES\nregion=cn\n"
        )
        self.assertTrue(result["override_presence"]["auth_url"])
        self.assertTrue(result["override_presence"]["token_url"])
        self.assertEqual(result["region"], "cn")
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertNotIn("PRIVATE_SCOPES", json.dumps(result))

    def test_absent_encrypted_and_unknown_values_stay_explicit(self):
        self.assertEqual(
            self.module["config_metadata"]("[other]\ntype=onedrive\n")["status"],
            "absent_selected_alias",
        )
        self.assertEqual(
            self.module["config_metadata"]("RCLONE_ENCRYPT_V0:\nSECRET")["status"],
            "encrypted_unread",
        )
        result = self.module["config_metadata"](
            "[onedrive]\ntype=alias\nregion=PRIVATE_REGION\ndrive_type=PRIVATE_TYPE\n"
        )
        self.assertEqual(result["type"], "unsupported_or_unknown")
        self.assertEqual(result["region"], "unknown")
        self.assertNotIn("PRIVATE", json.dumps(result))

    def fixture(self, directory):
        root = Path(directory)
        for path in ("usr/local/bin", "usr/bin", "home/ubuntu/.config/rclone"):
            (root / path).mkdir(parents=True, exist_ok=True)
        config = root / self.g["CONFIG"].lstrip("/")
        config.write_text(
            "[onedrive]\ntype=onedrive\ndrive_id=synthetic-drive\ndrive_type=personal\ntoken=SECRET\n"
        )
        config.chmod(0o600)
        view = self.support["LocalView"](root=str(root), owners=(os.getuid(),), seconds=5)
        return root, view

    @staticmethod
    def binary(root, path):
        result = root / path.lstrip("/")
        result.write_bytes(b"\x7fELFsynthetic identity fixture only")
        result.chmod(0o755)
        return result

    def test_fixed_precedence_executes_only_one_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root, view = self.fixture(directory)
            for path in self.g["CANDIDATES"]:
                self.binary(root, path)
            with patch.dict(
                self.g,
                version_metadata=lambda _fd: {
                    "status": "observed_version",
                    "version": "rclone v1.60.1",
                },
            ):
                result = self.module["collect"](view)
            self.assertEqual(result["selected_binary"], "/usr/local/bin/rclone")
            self.assertIn("version", result["binaries"][0])
            self.assertNotIn("version", result["binaries"][1])
            self.assertFalse(result["candidate_selection_is_effective_job_path"])
            self.assertNotIn("SECRET", json.dumps(result))

    def test_unsafe_first_candidate_does_not_execute_lower_priority(self):
        with tempfile.TemporaryDirectory() as directory:
            root, view = self.fixture(directory)
            first = self.binary(root, self.g["CANDIDATES"][0])
            first.chmod(0o777)
            self.binary(root, self.g["CANDIDATES"][1])
            calls = []
            with patch.dict(self.g, version_metadata=lambda fd: calls.append(fd)):
                result = self.module["collect"](view)
            self.assertEqual(calls, [])
            self.assertEqual(result["selected_binary"], "blocked_first_present_candidate")

    def test_binary_path_replacement_discards_old_identity_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root, view = self.fixture(directory)
            first = self.binary(root, self.g["CANDIDATES"][0])

            def replace(_fd):
                first.unlink()
                self.binary(root, self.g["CANDIDATES"][0])
                return {"status": "observed_version", "version": "rclone v1.60.1"}

            with patch.dict(self.g, version_metadata=replace):
                result = self.module["collect"](view)
            self.assertEqual(result["binaries"][0]["status"], "changed_during_observation")
            self.assertIsNone(result["binaries"][0]["sha256"])
            self.assertIsNone(result["binaries"][0]["version"])

    def test_private_config_unsafe_mode_is_unread(self):
        with tempfile.TemporaryDirectory() as directory:
            root, view = self.fixture(directory)
            (root / self.g["CONFIG"].lstrip("/")).chmod(0o644)
            result = self.module["collect_config"](view)
            self.assertEqual(result["status"], "unsafe_or_unavailable")
            self.assertEqual(view.text_bytes, 0)

    def test_binary_disappearance_after_version_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            root, view = self.fixture(directory)
            first = self.binary(root, self.g["CANDIDATES"][0])

            def disappear(_fd):
                first.unlink()
                return {"status": "observed_version", "version": "rclone v1.60.1"}

            with patch.dict(self.g, version_metadata=disappear):
                result = self.module["collect"](view)
            self.assertIn(
                result["binaries"][0]["status"],
                {"changed_during_observation", "disappeared_during_observation"},
            )
            self.assertIsNone(result["binaries"][0]["sha256"])
            self.assertIsNone(result["binaries"][0]["version"])

    def test_global_interruption_cannot_be_swallowed_as_optional(self):
        error = self.module["IdentityError"]("local_identity_deadline_or_interruption")
        with self.assertRaises(self.module["IdentityError"]):
            self.module["fatal_optional"](error)

    def test_owned_child_output_limit_and_deadline(self):
        for argv, kwargs, code in (
            (
                [sys.executable, "-I", "-S", "-c", "print('x'*100000)"],
                {"output_limit": 1024},
                "version_output_limit",
            ),
            (
                [sys.executable, "-I", "-S", "-c", "while True: pass"],
                {"seconds": 0.15},
                "version_deadline",
            ),
        ):
            with (
                self.subTest(code=code),
                self.assertRaisesRegex(self.module["IdentityError"], code),
            ):
                self.module["capture_owned"](argv, **kwargs)

    def test_owned_child_rss_watch_stops_without_security_mutation(self):
        with patch.dict(self.g, child_memory=lambda _pid: 129 * 1024 * 1024):
            with self.assertRaisesRegex(self.module["IdentityError"], "version_rss_watch_exceeded"):
                self.module["capture_owned"]([sys.executable, "-I", "-S", "-c", "while True: pass"])

    @unittest.skipUnless(
        Path("/usr/bin/rclone").exists(), "workspace local synthetic CLI binary absent"
    )
    def test_existing_workspace_rclone_version_uses_no_account_config(self):
        fd = os.open("/usr/bin/rclone", os.O_RDONLY)
        try:
            result = self.module["version_metadata"](fd)
        finally:
            os.close(fd)
        self.assertEqual(result["status"], "observed_version")
        self.assertRegex(result["version"], r"^rclone v")
        self.assertGreater(result["peak_rss_bytes"], 0)
        self.assertFalse(result["raw_output_returned"])

    def test_unsealed_repository_entry_refuses_before_reads(self):
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(TEMPLATE)], capture_output=True, timeout=5
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["error"], "sealed_console_launch_required")
        self.assertEqual(result.stderr, b"")


if __name__ == "__main__":
    unittest.main()
