"""V3 untrusted observations; no production or authenticated destination access."""

import hashlib
import io
import json
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import ops_backup_metadata_v3 as probe

REPO = Path(__file__).resolve().parents[1]
SECRET = "SYNTHETIC-NEVER-RETURN-TOKEN-CRON-OR-DUMP"


class MetadataV3Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="costflow-metadata-v2-")
        self.root = Path(self.temp.name)
        self.root.chmod(0o700)
        self.uid, self.gid = os.getuid(), os.getgid()
        self.home_uid, self.cron_gid = (1000, 112) if self.uid == 0 else (self.uid, self.gid)
        # Only non-root fixture runners map IDs; Ubuntu root tests use literal
        # observed production IDs and real chown on disposable files.
        for name, value in (
            ("CRON_ROOT_UID", self.uid),
            ("CRON_GID", self.cron_gid),
            ("HOME_UID", self.home_uid),
        ):
            patch = mock.patch.object(probe, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        for target, name in ((socket, "socket"), (subprocess, "Popen"), (os, "system")):
            patch = mock.patch.object(
                target, name, side_effect=AssertionError("external action forbidden")
            )
            patch.start()
            self.addCleanup(patch.stop)
        self.write(
            "/opt/costflow/backup.sh",
            'RCLONE_REMOTE="onedrive:costflow-backups"\nTOKEN="' + SECRET + '"\n',
            0o755,
        )
        self.write(
            "/opt/costflow/onedrive-upload.sh",
            'CFG="/home/ubuntu/.config/rclone/rclone.conf"\nREMOTE="onedrive:CostFlowBackups"\n',
            0o755,
        )
        self.write(
            "/home/ubuntu/cf-backup.sh", 'BACKUP_DIR="/home/ubuntu/backups"\n', 0o755, self.home_uid
        )
        self.write("/etc/cron.d/costflow-backup", "0 * * * * root /opt/costflow/backup.sh\n", 0o600)
        self.config = self.write(
            "/home/ubuntu/.config/rclone/rclone.conf",
            '[onedrive]\ntype = onedrive\ntoken = {"access_token":"'
            + SECRET
            + '"}\nclient_secret = '
            + SECRET
            + "\n[unselected-private]\ntype = local\n",
            0o600,
        )
        self.mkdir("/home/ubuntu/backups", uid=self.home_uid)
        self.mkdir("/opt/costflow/backups/daily")
        self.dump = self.write(
            "/opt/costflow/backups/hourly/costflow-20261003-120000.dump.zst", SECRET
        )
        self.write(
            "/opt/costflow/backups/hourly/" + self.dump.name + ".sha256",
            "1" * 64 + "  " + self.dump.name + "\n",
        )
        self.spool = self.mkdir(probe.CRON_SPOOL, mode=0o1730, gid=self.cron_gid)
        self.cron_root = self.write(
            probe.CRON_SPOOL + "/root", SECRET, 0o600, self.uid, self.cron_gid
        )
        self.cron_ubuntu = self.write(
            probe.CRON_SPOOL + "/ubuntu", SECRET, 0o600, self.home_uid, self.cron_gid
        )
        if self.uid == 0:
            for path in ("/home/ubuntu", "/home/ubuntu/.config", "/home/ubuntu/.config/rclone"):
                os.chown(self.root / path.lstrip("/"), self.home_uid, self.home_uid)
            os.chown(self.config, 0, self.home_uid)
        self.view = probe.LocalView(str(self.root), owners={self.uid, self.home_uid})

    def tearDown(self):
        self.temp.cleanup()

    def mkdir(self, path, mode=0o755, uid=None, gid=None):
        target = self.root / path.lstrip("/")
        target.mkdir(parents=True, exist_ok=True)
        # Ancestors belong to the current trusted fixture owner, never /tmp.
        for parent in target.parents:
            if parent == self.root:
                break
            parent.chmod(0o755)
        target.chmod(mode)
        if self.uid == 0:
            os.chown(target, self.uid if uid is None else uid, self.gid if gid is None else gid)
        return target

    def write(self, path, content, mode=0o600, uid=None, gid=None):
        target = self.root / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        target.chmod(mode)
        if self.uid == 0:
            os.chown(target, self.uid if uid is None else uid, self.gid if gid is None else gid)
        return target

    def artifact(self, directory="/opt/costflow/backups/hourly"):
        result = probe.collect(self.view)
        section = next(row for row in result["backups"] if row["directory"] == directory)
        return result, section, section["latest"][0] if section["latest"] else None

    def test_actual_v2_0664_failure_is_now_untrusted_observation(self):
        self.dump.chmod(0o664)
        if self.uid == 0:
            os.chown(self.dump, 1000, 1000)
        result, section, artifact = self.artifact()
        self.assertEqual(result["status"], "partial_observation")
        self.assertEqual(artifact["mode"], "0664")
        self.assertIn("group_or_other_writable", artifact["flags"])
        self.assertIn("untrusted_stat_only", artifact["flags"])
        self.assertIn("not_atomic_snapshot", artifact["flags"])
        self.assertTrue(artifact["stat_pair_match"])
        self.assertEqual(section["issue_counts"]["group_or_other_writable"], 1)
        self.assertEqual(artifact["coverage"], "unknown")
        self.assertFalse(artifact["content_read"])
        self.assertFalse(artifact["hash_verified"])
        self.assertEqual(len(result["scripts"]), 3)

    def test_content_reader_still_rejects_0664(self):
        self.dump.chmod(0o664)
        self.view.stage = "backup_metadata"
        with self.assertRaisesRegex(probe.ProbeError, "unsafe_ownership_or_mode"):
            self.view.read("/opt/costflow/backups/hourly/" + self.dump.name)

    def test_no_dump_sidecar_or_cron_leaf_open_or_body_read(self):
        native = os.open

        def guard(path, flags, *args, **kwargs):
            self.assertFalse(probe.ARTIFACT.fullmatch(Path(str(path)).name))
            self.assertFalse(str(path).endswith(".sha256"))
            if not flags & os.O_DIRECTORY:
                self.assertNotIn(str(path), {"root", "ubuntu"})
            self.assertFalse(flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC))
            return native(path, flags, *args, **kwargs)

        with mock.patch.object(probe.os, "open", side_effect=guard):
            result, section, artifact = self.artifact()
        self.assertFalse(result["scope"]["checksum_sidecar_contents_read"])
        self.assertFalse(artifact["checksum_metadata"]["content_read"])
        self.assertIsNone(artifact["recorded_sha256_assertion"])
        self.assertNotIn(SECRET, json.dumps(result))

    @unittest.skipUnless(
        os.getuid() == 0, "real ownership mutations only in synthetic Ubuntu root fixture"
    )
    def test_foreign_owner_artifact_is_observed_without_trust(self):
        os.chown(self.dump, 999, 999)
        _result, section, artifact = self.artifact()
        self.assertEqual(artifact["uid"], 999)
        self.assertIn("owner_not_allowed_for_content", artifact["flags"])
        self.assertEqual(section["issue_counts"]["owner_not_allowed_for_content"], 1)

    def test_symlink_artifact_is_not_followed_or_counted_as_dump_bytes(self):
        self.dump.unlink()
        self.dump.symlink_to(self.config)
        result, section, artifact = self.artifact()
        self.assertEqual(artifact["type"], "symlink")
        self.assertIn("not_regular_file", artifact["flags"])
        self.assertEqual(section["observed_regular_bytes"], 0)
        self.assertEqual(section["observed_regular_count"], 0)
        self.assertNotIn(SECRET, json.dumps(result))

    def test_directory_and_fifo_artifacts_are_metadata_only(self):
        self.dump.unlink()
        for kind in ("directory", "fifo"):
            with self.subTest(kind=kind):
                if kind == "directory":
                    self.dump.mkdir()
                else:
                    os.mkfifo(self.dump, 0o600)
                _result, section, artifact = self.artifact()
                self.assertEqual(artifact["type"], "other")
                self.assertEqual(section["observed_regular_bytes"], 0)
                if kind == "directory":
                    self.dump.rmdir()
                else:
                    self.dump.unlink()

    def test_hardlink_flags_do_not_veto_observation(self):
        os.link(self.dump, self.root / "fixture-twin")
        result, _section, artifact = self.artifact()
        self.assertEqual(result["status"], "partial_observation")
        self.assertEqual(artifact["links"], 2)
        self.assertIn("multiple_links", artifact["flags"])

    def test_artifact_replacement_between_stats_is_flagged(self):
        original = os.stat
        observed = 0

        def race(path, *args, **kwargs):
            nonlocal observed
            if path == self.dump.name:
                observed += 1
                if observed == 2:
                    self.dump.unlink()
                    self.dump.write_text("replacement")
                    self.dump.chmod(0o664)
            return original(path, *args, **kwargs)

        with mock.patch.object(probe.os, "stat", side_effect=race):
            result, section, artifact = self.artifact()
        self.assertEqual(result["status"], "partial_observation")
        self.assertFalse(artifact["stat_pair_match"])
        self.assertIn("changed_during_observation", artifact["flags"])
        self.assertEqual(section["issue_counts"]["changed_during_observation"], 1)
        self.assertFalse(section["directory_pair_match"])

    def test_artifact_disappearance_between_stats_is_visible(self):
        original = os.stat
        observed = 0

        def disappear(path, *args, **kwargs):
            nonlocal observed
            if path == self.dump.name:
                observed += 1
                if observed == 2:
                    self.dump.unlink()
            return original(path, *args, **kwargs)

        with mock.patch.object(probe.os, "stat", side_effect=disappear):
            _result, section, artifact = self.artifact()
        self.assertEqual(artifact["status"], "disappeared")
        self.assertIsNone(artifact["stat_pair_match"])
        self.assertEqual(section["issue_counts"]["stat_disappeared"], 1)

    def test_second_stat_failure_is_not_success_or_silent(self):
        original = os.stat
        observed = 0

        def unavailable(path, *args, **kwargs):
            nonlocal observed
            if path == self.dump.name:
                observed += 1
                if observed == 2:
                    raise PermissionError(SECRET)
            return original(path, *args, **kwargs)

        with mock.patch.object(probe.os, "stat", side_effect=unavailable):
            result, section, artifact = self.artifact()
        self.assertEqual(artifact["status"], "unavailable")
        self.assertIn("stat_comparison_unavailable", artifact["flags"])
        self.assertEqual(section["issue_counts"]["stat_unavailable"], 1)
        self.assertEqual(artifact["diagnostic"]["path_category"], "backup_artifact")
        self.assertNotIn(SECRET, json.dumps(result))

    def test_unsafe_backup_directory_is_reported_without_descent(self):
        self.dump.parent.chmod(0o775)
        result, section, artifact = self.artifact()
        self.assertEqual(result["status"], "partial_observation")
        self.assertEqual(section["status"], "unsafe_unread")
        self.assertFalse(section["scan_complete"])
        self.assertEqual(section["diagnostic"]["path_category"], "backup_directory")
        self.assertIsNone(artifact)
        self.assertEqual(len(result["configs"]), 1)

    def test_backup_ancestor_symlink_is_reported_without_following(self):
        parent = self.root / "opt/costflow/backups"
        parent.rename(parent.with_name("fixture-original-backups"))
        parent.symlink_to(parent.with_name("fixture-original-backups"))
        result = probe.collect(self.view)
        affected = [r for r in result["backups"] if r["directory"].startswith("/opt/")]
        self.assertTrue(all(r["status"] == "unavailable" and not r["latest"] for r in affected))
        self.assertEqual(result["status"], "partial_observation")

    def test_missing_optional_paths_are_explicit_records(self):
        self.config.unlink()
        (self.root / "opt/costflow/backup.sh").unlink()
        (self.root / "opt/costflow/backups/daily").rmdir()
        result = probe.collect(self.view)
        self.assertEqual(len(result["scripts"]), 3)
        self.assertEqual(result["scripts"][0]["status"], "absent")
        self.assertEqual(result["configs"][0]["status"], "absent")
        self.assertEqual(len(result["backups"]), 3)
        self.assertEqual(
            next(r for r in result["backups"] if r["directory"].endswith("/daily"))["status"],
            "absent",
        )

    def test_unsafe_config_body_is_never_read_and_other_sections_survive(self):
        self.config.chmod(0o644)
        native = self.view.read

        def guard(path, *args, **kwargs):
            self.assertNotEqual(path, "/home/ubuntu/.config/rclone/rclone.conf")
            return native(path, *args, **kwargs)

        with mock.patch.object(self.view, "read", side_effect=guard):
            result, _section, artifact = self.artifact()
        self.assertEqual(result["configs"][0]["status"], "unsafe_unread")
        self.assertFalse(result["configs"][0]["content_read"])
        self.assertEqual(
            result["configs"][0]["diagnostic"]["issue_id"],
            "rclone_config.rclone_config.private_group_or_other_access",
        )
        self.assertIsNotNone(artifact)
        self.assertNotIn(SECRET, json.dumps(result))

    def test_unsafe_script_is_unread_and_not_used_for_aliases(self):
        for path in probe.KNOWN_SCRIPTS:
            (self.root / path.lstrip("/")).chmod(0o664)
        result = probe.collect(self.view)
        self.assertTrue(
            all(r["status"] == "unsafe_unread" and not r["content_read"] for r in result["scripts"])
        )
        self.assertEqual(result["configs"][0]["selected_remote_types"], [])
        self.assertTrue(all(r["declarations"] is None for r in result["scripts"]))

    def test_private_config_symlink_is_unread_and_visible(self):
        self.config.unlink()
        self.config.symlink_to(self.dump)
        result = probe.collect(self.view)
        self.assertEqual(result["configs"][0]["status"], "unsafe_unread")
        self.assertFalse(result["configs"][0]["content_read"])

    def test_script_content_identity_replacement_is_not_returned(self):
        native_read = self.view.read

        def replace_after_read(path, *args, **kwargs):
            content = native_read(path, *args, **kwargs)
            if path == probe.KNOWN_SCRIPTS[0]:
                target = self.root / path.lstrip("/")
                target.unlink()
                target.write_text("replacement")
                target.chmod(0o600)
            return content

        with mock.patch.object(self.view, "read", side_effect=replace_after_read):
            result = probe.collect(self.view)
        self.assertEqual(result["scripts"][0]["status"], "unavailable")
        self.assertEqual(result["scripts"][0]["error"], "input_changed_during_read")
        self.assertTrue(result["scripts"][0]["content_read"])
        self.assertIsNone(result["scripts"][0]["sha256"])
        self.assertIsNone(result["scripts"][0]["declarations"])

    def test_bad_encoding_and_oversize_are_optional_not_global_failure(self):
        for kind in ("encoding", "oversize"):
            with self.subTest(kind=kind):
                self.config.write_bytes(
                    b"\xff" if kind == "encoding" else b"x" * (probe.MAX_CONFIG + 1)
                )
                result = probe.collect(self.view)
                config = result["configs"][0]
                self.assertEqual(config["status"], "unavailable")
                self.assertEqual(
                    config["error"],
                    "metadata_encoding_invalid"
                    if kind == "encoding"
                    else "input_file_limit_exceeded",
                )
                self.assertEqual(config["diagnostic"]["stage"], "rclone_config")
                self.assertEqual(config["content_read"], kind == "encoding")

    def test_sidecar_modes_encoding_symlinks_only_stat_observed(self):
        sidecar = self.dump.with_name(self.dump.name + ".sha256")
        sidecar.write_bytes(b"\xff" * 700)
        sidecar.chmod(0o664)
        _result, section, artifact = self.artifact()
        self.assertEqual(artifact["checksum_metadata"]["mode"], "0664")
        self.assertIn("group_or_other_writable", artifact["checksum_metadata"]["flags"])
        self.assertEqual(section["issue_counts"]["checksum_group_or_other_writable"], 1)
        self.assertFalse(artifact["checksum_metadata"]["content_read"])
        sidecar.unlink()
        sidecar.symlink_to(self.config)
        _result, _section, artifact = self.artifact()
        self.assertEqual(artifact["checksum_metadata"]["type"], "symlink")
        self.assertIsNone(artifact["recorded_sha256_assertion"])

    def test_timestamp_failure_is_a_visible_stat_flag(self):
        timestamp = probe._timestamp

        def unavailable(value):
            if value == self.dump.stat().st_mtime:
                raise OverflowError(SECRET)
            return timestamp(value)

        with mock.patch.object(probe, "_timestamp", side_effect=unavailable):
            _result, _section, artifact = self.artifact()
        self.assertIn("timestamp_unavailable", artifact["flags"])
        self.assertIsNone(artifact["mtime_utc"])

    def test_deadline_and_global_text_or_entry_budget_are_fatal(self):
        for code in (
            "deadline_exceeded",
            "input_limit_exceeded",
            "metadata_traversal_limit",
            "output_limit_exceeded",
        ):
            with (
                self.subTest(code=code),
                mock.patch.object(self.view, "info", side_effect=probe.ProbeError(code)),
            ):
                with self.assertRaisesRegex(probe.ProbeError, code):
                    probe.collect(self.view)

    def test_directory_local_cap_is_visible_and_other_sections_survive(self):
        with mock.patch.object(probe, "MAX_DIRECTORY", 1):
            result, section, _artifact = self.artifact()
        self.assertEqual(section["status"], "observation_limit")
        self.assertFalse(section["scan_complete"])
        self.assertEqual(section["error"], "directory_observation_limit")
        self.assertEqual(len(result["scripts"]), 3)

    def test_system_cron_completion_and_declared_extra_paths_stay_unread(self):
        self.write("/etc/cron.d/costflow-private-job", SECRET, 0o777)
        self.write("/etc/costflow-host-inventory/recovery-metadata.json", SECRET, 0o644)
        self.write("/opt/costflow/private/rclone.conf", SECRET)
        self.write(
            "/opt/costflow/backup.sh",
            'RCLONE_CONFIG="/opt/costflow/private/rclone.conf"\nRCLONE_REMOTE="onedrive:costflow-backups"\n',
            0o755,
        )
        native = self.view.read

        def guard(path, *args, **kwargs):
            self.assertFalse(path.startswith("/etc/cron.d/"))
            self.assertNotIn(path, {probe.METADATA, "/opt/costflow/private/rclone.conf"})
            return native(path, *args, **kwargs)

        with mock.patch.object(self.view, "read", side_effect=guard):
            result = probe.collect(self.view)
        self.assertEqual(result["matching_system_cron"], [])
        self.assertIsNone(result["prior_owner_completion_metadata"])
        self.assertFalse(result["scope"]["declared_extra_paths_read"])

    def test_all_warning_sections_fit_original_output_cap_with_visible_omission(self):
        for path in probe.KNOWN_SCRIPTS:
            (self.root / path.lstrip("/")).chmod(0o664)
        self.config.chmod(0o644)
        for directory in probe.BACKUPS:
            for hour in ("130000", "140000"):
                target = self.write(
                    directory + "/costflow-20261003-" + hour + ".dump.zst", SECRET, 0o664
                )
                self.write(directory + "/" + target.name + ".sha256", SECRET, 0o664)
        result = probe.collect(self.view)
        before = len(json.dumps(result, separators=(",", ":")).encode())
        rendered = probe._render_observation(result)
        self.assertLessEqual(len(rendered.encode()), probe.MAX_OUTPUT)
        self.assertEqual(len(result["scripts"]), 3)
        self.assertEqual(len(result["configs"]), 1)
        self.assertEqual(len(result["backups"]), 3)
        self.assertTrue(
            all(r["issue_counts"]["group_or_other_writable"] >= 2 for r in result["backups"])
        )
        if before > probe.MAX_OUTPUT:
            self.assertTrue(result["output_detail_truncated"])
            self.assertGreater(sum(r["omitted_detail_rows"] for r in result["backups"]), 0)

    def test_main_returns_partial_observation_without_false_success(self):
        self.dump.chmod(0o664)
        output = io.StringIO()
        with (
            mock.patch.object(probe, "_preflight", return_value=self.view),
            mock.patch.object(probe.signal, "signal"),
            mock.patch.object(probe.signal, "setitimer"),
            mock.patch.object(probe.sys, "stdout", output),
        ):
            self.assertEqual(probe.main(), 0)
        record = json.loads(output.getvalue())
        self.assertEqual(record["status"], "partial_observation")
        self.assertEqual(record["coverage"], "unknown")
        self.assertNotIn(SECRET, output.getvalue())

    def test_original_v2_executable_bytes_are_immutable(self):
        records = (
            (
                "scripts/ops_backup_metadata_v2.py",
                "4a0017879121959b2a3921b93d9ad702fe3bdb4a4a24cf8bc92cdcfa87ab4a68",
            ),
            (
                "scripts/ops_backup_metadata_delivery_v2.py",
                "609e6b34e106c0e8bcc79b125ec2dd9f160a503930f5c8a0631e4fb5c557057d",
            ),
        )
        for path, sha in records:
            self.assertEqual(hashlib.sha256((REPO / path).read_bytes()).hexdigest(), sha)


if __name__ == "__main__":
    unittest.main()
