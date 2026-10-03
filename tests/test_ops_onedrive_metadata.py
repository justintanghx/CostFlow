"""Scope, output-redaction and stop-on-failure contracts; no account access."""

import hashlib
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "scripts/ops_onedrive_metadata.py"


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.m = runpy.run_path(str(SOURCE), run_name="offline_metadata_test")
        self.g = self.m["observe"].__globals__
        self.secret = "SYNTHETIC_TOKEN_SECRET_NEVER_OUTPUT"
        self.drive = "synthetic-existing-drive"
        self.digest = hashlib.sha256(self.drive.encode()).hexdigest()

    def config(self, extra="", region=""):
        return ("[unrelated]\ntoken=UNRELATED_SECRET\n[onedrive]\ntype=onedrive\n"
                "drive_type=personal\ndrive_id=" + self.drive + "\ntoken=" + self.secret + "\n"
                + region + extra).encode()

    def test_missing_region_uses_official_default_without_token_decode(self):
        with patch.dict(self.g, DRIVE_SHA=self.digest):
            value = self.m["config_binding"](self.config())
        self.assertNotIn("token", value)
        self.assertNotIn(self.secret, repr(value))
        self.assertNotIn("region", value)

    def test_binding_and_custom_routing_fail_before_account_access(self):
        cases = ["root_folder_id=PRIVATE_ROOT\n", "auth_url=https://private.invalid\n",
                 "token_url=https://private.invalid\n", "tenant=PRIVATE_TENANT\n",
                 "client_credentials=true\n", "access_scopes=OTHER_SCOPES\n",
                 "encoding=Slash\n"]
        with patch.dict(self.g, DRIVE_SHA=self.digest):
            for text in cases:
                with self.subTest(text=text), self.assertRaises(self.g["IdentityError"]):
                    self.m["config_binding"](self.config(extra=text))
            for region in ["region=cn\n", "region=\n"]:
                with self.subTest(region=region), self.assertRaises(self.g["IdentityError"]):
                    self.m["config_binding"](self.config(region=region))

    def test_duplicate_binding_or_defaults_are_not_inherited(self):
        with patch.dict(self.g, DRIVE_SHA=self.digest):
            for text in [self.config(extra="drive_id=OTHER_PRIVATE_ID\n"),
                         b"[DEFAULT]\nroot_folder_id=HIDDEN\n" + self.config(),
                         self.config() + b"[onedrive]\ntoken=SECRET\n"]:
                with self.subTest(text=text), self.assertRaises((self.g["IdentityError"], self.g["configparser"].Error)):
                    self.m["config_binding"](text)

    def test_quota_only_returns_allowlisted_numbers(self):
        value = self.m["safe_result"](json.dumps({"total": 99, "used": 10, "free": True,
            "trashed": -1, "drive_id": "PRIVATE_ID", "token": self.secret}).encode())
        self.assertEqual(value, {"total": 99, "used": 10, "free": None, "trashed": None})
        self.assertNotIn("PRIVATE", repr(value))

    def object_body(self, **changes):
        value = {"IsDir": False, "Name": self.g["KEYS"][0].rsplit("/", 1)[1], "Size": 42,
                 "ModTime": "2026-10-03T13:01:10Z", "ID": "PRIVATE_ID",
                 "OrigID": "PRIVATE_ORIGIN", "URL": "https://private.invalid/SECRET",
                 "token": self.secret}
        value.update(changes)
        return json.dumps(value).encode()

    def test_exact_object_discards_ids_urls_and_credentials(self):
        value = self.m["safe_result"](self.object_body(), self.g["KEYS"][0])
        self.assertEqual(set(value), {"key", "status", "bytes", "mtime"})
        self.assertEqual(value["status"], "observed")
        self.assertEqual(value["mtime"], "2026-10-03T13:01:10Z")
        self.assertNotIn("PRIVATE", repr(value))
        self.assertNotIn("SECRET", repr(value))

    def test_python310_rfc3339_nanos_are_validated_and_preserved(self):
        stamp = "2026-10-03T13:01:10.123456789Z"
        value = self.m["safe_result"](self.object_body(ModTime=stamp), self.g["KEYS"][0])
        self.assertEqual(value["mtime"], stamp)
        with self.assertRaises(ValueError):
            self.m["safe_result"](self.object_body(ModTime="2026-02-30T13:01:10.123456789Z"),
                                   self.g["KEYS"][0])

    def test_null_is_unknown_not_fallback_search(self):
        value = self.m["safe_result"](b"null", self.g["KEYS"][0])
        self.assertEqual(value["status"], "not_observed")
        self.assertIsNone(value["bytes"])

    def test_directory_wrong_name_and_bad_dates_cannot_be_observed(self):
        for values in [{"IsDir": True}, {"Name": "other.dump.zst"}, {"Size": True},
                       {"Size": -1}, {"ModTime": "SECRET"}, {"ModTime": "2026-10-03T13:01:10"}]:
            with self.subTest(values=values), self.assertRaises(self.g["IdentityError"]):
                self.m["safe_result"](self.object_body(**values), self.g["KEYS"][0])

    def observation(self, captures, config_reads=None):
        calls = []
        fixture = self.config()
        reads = iter(config_reads) if config_reads else None
        fd = os.open(os.devnull, os.O_RDONLY)
        def capture(argv, *args, **kwargs):
            calls.append((argv, kwargs))
            value = captures[len(calls)-1]
            if isinstance(value, Exception):
                raise value
            return value
        overrides = {"DRIVE_SHA": self.digest, "PARENT_BUDGET": 1024**3,
            "binary_open": lambda deadline: (fd, object()), "binary_same": lambda *args: None,
            "config_read": lambda: next(reads) if reads else fixture, "capture_owned": capture}
        with patch.dict(self.g, **overrides):
            value = self.m["observe"]()
        return value, calls

    def test_only_three_fixed_sequential_argv_shapes(self):
        captures = [(0, b'{"total":100,"used":2,"free":98}', False, 10),
                    (0, self.object_body(), False, 11), (0, b"null", False, 12)]
        value, calls = self.observation(captures)
        self.assertEqual(len(calls), 3)
        self.assertEqual(value["status"], "metadata_observation")
        for argv, limits in calls:
            self.assertEqual(argv[1:1+len(self.g["COMMON"])], self.g["COMMON"])
            self.assertLessEqual(limits["seconds"], 30)
            self.assertEqual(limits["output_limit"], 256*1024)
            self.assertNotIn("--hash", argv)
            self.assertNotIn("--metadata", argv)
        self.assertEqual(calls[0][0][-3:], ["about", self.g["ROUTE"], "--json"])
        for n in (1, 2):
            self.assertEqual(calls[n][0][-5:], ["lsjson", self.g["ROUTE"]+"/"+self.g["KEYS"][n-1],
                                              "--stat", "--files-only", "--no-mimetype"])
        self.assertNotIn(self.secret, json.dumps(value))
        self.assertFalse(value["token_persistence_verified"])

    def test_nonzero_and_save_error_stop_without_second_request(self):
        for status, stderr, expected in [(7, False, "rclone_nonzero"), (0, True, "rclone_stderr")]:
            with self.subTest(status=status, stderr=stderr):
                value, calls = self.observation([(status, b'{"total":1}', stderr, 1)])
                self.assertEqual(len(calls), 1)
                self.assertEqual(value["error"], expected)
                self.assertIsNone(value["quota"])

    def test_capture_failure_is_generic_and_stops(self):
        for error, code in [(self.g["IdentityError"]("version_output_limit"), "output_limit"),
                            (self.g["IdentityError"]("version_deadline"), "time_limit"),
                            (ValueError("PRIVATE_RAW_PROVIDER_ERROR"), "local_or_result_failure")]:
            with self.subTest(code=code):
                value, calls = self.observation([error])
                self.assertEqual(len(calls), 1)
                self.assertEqual(value["error"], code)
                self.assertNotIn("PRIVATE", json.dumps(value))

    def test_normal_token_rewrite_is_observed_without_export_or_rollback(self):
        first = self.config()
        changed = first.replace(self.secret.encode(), b"ROTATED_SYNTHETIC_SECRET")
        reads = [first, first, changed, changed, changed, changed, changed]
        value, calls = self.observation([(0, b'{"total":1}', False, 1),
            (0, self.object_body(), False, 1), (0, b"null", False, 1)], reads)
        self.assertEqual(len(calls), 3)
        self.assertTrue(value["config_changed"])
        self.assertFalse(value["token_persistence_verified"])
        self.assertNotIn("SECRET", json.dumps(value))

    def test_different_drive_after_call_stops_the_chain(self):
        first = self.config()
        changed = first.replace(self.drive.encode(), b"OTHER_DRIVE_SECRET")
        value, calls = self.observation([(0, b'{"total":1}', False, 1)],
                                       [first, first, changed, changed])
        self.assertEqual(len(calls), 1)
        self.assertEqual(value["error"], "config_binding_mismatch")
        self.assertNotIn("OTHER_DRIVE", json.dumps(value))

    def test_owned_capture_bounds_time_output_and_discards_raw_stderr(self):
        capture = self.m["capture_owned"]
        for code, kwargs in [("import time;time.sleep(1)", {"seconds": 0.1}),
                             ("print('X'*10000)", {"output_limit": 1024})]:
            with self.subTest(code=code), self.assertRaises(self.g["IdentityError"]):
                capture([sys.executable, "-c", code], **kwargs)
        status, body, stderr, _peak = capture([sys.executable, "-c",
            "import sys;sys.stderr.write('PRIVATE_TOKEN_SECRET');print('{}')"])
        self.assertEqual(status, 0)
        self.assertEqual(body, b"{}\n")
        self.assertTrue(stderr)

    def test_private_file_reader_blocks_symlink_and_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / self.g["CONFIG"].lstrip("/")
            config.parent.mkdir(parents=True)
            config.write_bytes(self.config())
            config.chmod(0o600)
            with patch.dict(self.g, BASE=folder, FILE_OWNERS=(os.getuid(),),
                            DIRECTORY_OWNERS=(0, os.getuid()), CONFIG_GROUPS=(os.getgid(),)):
                self.assertEqual(self.m["config_read"](), self.config())
                config.chmod(0o644)
                with self.assertRaises(self.g["IdentityError"]):
                    self.m["config_read"]()
                config.unlink()
                config.symlink_to("/dev/null")
                with self.assertRaises(OSError):
                    self.m["config_read"]()

    def test_unisolated_entry_never_launches(self):
        with patch.dict(self.g, observe=lambda: self.fail("must not observe")):
            with patch("builtins.print") as output:
                self.assertEqual(self.m["main"](), 1)
                self.assertIn("isolated_owner_console_required", output.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
