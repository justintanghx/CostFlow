"""Bounded synthetic fixtures; native Ubuntu root tests use actual 0:112/1000 IDs."""

import ast
import hashlib
import io
import json
import os
import socket
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import ops_backup_metadata_v2 as probe

REPO = Path(__file__).resolve().parents[1]
SECRET = "SYNTHETIC-NEVER-RETURN-TOKEN-CRON-OR-DUMP"


class FrozenPolicyTests(unittest.TestCase):
    def test_fixed_observed_identity_and_paths(self):
        self.assertEqual((probe.CRON_ROOT_UID, probe.CRON_GID, probe.HOME_UID), (0, 112, 1000))
        self.assertEqual(probe.CRON_FILES, ())
        self.assertEqual(probe.CONFIGS, ("/home/ubuntu/.config/rclone/rclone.conf",))
        self.assertNotIn("/opt/supabase", repr((probe.ROOTS, probe.KNOWN_SCRIPTS, probe.BACKUPS)))
        ast.parse(
            (REPO / "scripts/ops_backup_metadata_v2.py").read_bytes(), feature_version=(3, 10)
        )

    def test_original_consumed_probe_remains_exact(self):
        data = (REPO / "scripts/ops_backup_metadata.py").read_bytes()
        self.assertEqual(
            hashlib.sha256(data).hexdigest(),
            "c3b1b483334fbad2d8e0c07050240f1b444c3483d5b8ca34f254d66b6f9e61d9",
        )


class MetadataV2Tests(unittest.TestCase):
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

    def test_observed_cron_spool_is_stat_only(self):
        opened = []
        original = os.open

        def observe(path, flags, *args, **kwargs):
            opened.append(str(path))
            self.assertFalse(flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC))
            self.assertNotIn(str(path), {"root", "ubuntu"})
            return original(path, flags, *args, **kwargs)

        with mock.patch.object(probe.os, "open", side_effect=observe):
            result = probe._cron_spool_metadata(self.view)
        self.assertEqual(result["status"], "metadata_only")
        self.assertFalse(result["content_read"])
        self.assertFalse(result["job_routing_verified"])
        self.assertEqual(result["parent"], {"uid": self.uid, "gid": self.cron_gid, "mode": "1730"})
        self.assertEqual([row["uid"] for row in result["files"]], [self.uid, self.home_uid])
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertIn("crontabs", opened)

    def test_ordinary_content_reader_still_rejects_cron_parent(self):
        self.view.stage = "system_cron"
        with self.assertRaises(probe.ProbeError) as raised:
            self.view.read(probe.CRON_SPOOL + "/root")
        self.assertEqual(raised.exception.diagnostic["reason"], "group_or_other_writable")
        self.assertEqual(raised.exception.diagnostic["path_category"], "cron_spool_parent")

    def test_optional_normal_cron_does_not_block_core_metadata(self):
        reads = []
        native_read = self.view.read

        def observe(path, *args, **kwargs):
            reads.append(path)
            self.assertFalse(path.startswith(probe.CRON_SPOOL))
            self.assertFalse(probe.ARTIFACT.fullmatch(Path(path).name))
            return native_read(path, *args, **kwargs)

        with mock.patch.object(self.view, "read", side_effect=observe):
            result = probe.collect(self.view)
        self.assertEqual(result["status"], "metadata_only")
        self.assertEqual(len(result["scripts"]), 3)
        self.assertEqual(
            result["configs"][0]["selected_remote_types"],
            [{"alias": "onedrive", "type": "onedrive"}],
        )
        self.assertEqual(result["configs"][0]["mode"], "0600")
        artifact = next(row["latest"][0] for row in result["backups"] if row["latest"])
        self.assertEqual(artifact["recorded_sha256_assertion"], "1" * 64)
        self.assertFalse(artifact["hash_verified"])
        self.assertFalse(result["scope"]["cron_job_routing_complete"])
        self.assertFalse(result["scope"]["production_restore_accepted"])
        rendered = json.dumps(result)
        for secret in (SECRET, "access_token", "client_secret", "unselected-private"):
            self.assertNotIn(secret, rendered)
        self.assertLess(len(rendered.encode()), probe.MAX_OUTPUT)

    def test_optional_cron_drift_stays_visible_and_core_continues(self):
        self.spool.chmod(0o1777)
        result = probe.collect(self.view)
        self.assertEqual(result["status"], "metadata_only")
        self.assertEqual(result["cron_spool_metadata"]["status"], "unqualified")
        self.assertEqual(
            result["cron_spool_metadata"]["diagnostic"]["issue_id"],
            "cron_spool_stat_only.cron_spool_parent.cron_parent_identity_drift",
        )
        self.assertEqual(len(result["configs"]), 1)
        self.assertEqual(len(result["backups"]), 3)

    def test_unobserved_declared_paths_are_never_read(self):
        extra = self.write("/opt/costflow/private/rclone.conf", SECRET)
        self.write(
            "/opt/costflow/backup.sh",
            'RCLONE_CONFIG="/opt/costflow/private/rclone.conf"\nBACKUP_DIR="/opt/costflow/private/backups"\nRCLONE_REMOTE="onedrive:costflow-backups"\n',
            0o755,
        )
        self.write("/home/ubuntu/projects/costflow/backup.sh", SECRET)
        self.write("/opt/supabase/backup.sh", SECRET)
        reads = []
        read = self.view.read

        def observe(path, *args, **kwargs):
            reads.append(path)
            return read(path, *args, **kwargs)

        with mock.patch.object(self.view, "read", side_effect=observe):
            result = probe.collect(self.view)
        self.assertNotIn("/opt/costflow/private/rclone.conf", reads)
        self.assertEqual({row["path"] for row in result["scripts"]}, set(probe.KNOWN_SCRIPTS))
        self.assertTrue(extra.exists())
        self.assertFalse(result["scope"]["declared_extra_paths_read"])

    def test_system_cron_and_completion_contents_are_not_read_or_listed(self):
        self.write("/etc/cron.d/costflow-private-job", SECRET, 0o777)
        self.write("/etc/costflow-host-inventory/recovery-metadata.json", SECRET, 0o644)
        read, listing = self.view.read, self.view.listing

        def bounded_read(path, *args, **kwargs):
            self.assertFalse(path.startswith("/etc/cron.d/"))
            self.assertNotEqual(path, probe.METADATA)
            return read(path, *args, **kwargs)

        def bounded_listing(path):
            self.assertNotEqual(path, "/etc/cron.d")
            return listing(path)

        with (
            mock.patch.object(self.view, "read", side_effect=bounded_read),
            mock.patch.object(self.view, "listing", side_effect=bounded_listing),
        ):
            result = probe.collect(self.view)
        self.assertEqual(result["matching_system_cron"], [])
        self.assertIsNone(result["prior_owner_completion_metadata"])
        self.assertFalse(result["scope"]["system_cron_contents_read"])
        self.assertFalse(result["scope"]["owner_completion_contents_read"])
        self.assertEqual(result["status"], "metadata_only")

    def test_wrong_parent_mode_is_optional_and_narrow(self):
        for mode in (0o0755, 0o0770, 0o1770, 0o1733, 0o3730):
            with self.subTest(mode=mode):
                self.spool.chmod(mode)
                result = probe._cron_spool_metadata(self.view)
                self.assertEqual(result["status"], "unqualified")
                self.assertEqual(result["diagnostic"]["observed"]["mode"], format(mode, "04o"))
                self.assertEqual(result["diagnostic"]["expected"]["gid"], self.cron_gid)

    @unittest.skipUnless(os.getuid() == 0, "real UID/GID mutations only inside Ubuntu root fixture")
    def test_wrong_parent_owner_and_group(self):
        for uid, gid in ((1000, 112), (0, 111), (0, 0)):
            with self.subTest(uid=uid, gid=gid):
                os.chown(self.spool, uid, gid)
                result = probe._cron_spool_metadata(self.view)
                self.assertEqual(result["status"], "unqualified")
                self.assertEqual(result["diagnostic"]["observed"]["uid"], uid)
                self.assertEqual(result["diagnostic"]["observed"]["gid"], gid)

    @unittest.skipUnless(os.getuid() == 0, "real UID/GID mutations only inside Ubuntu root fixture")
    def test_wrong_cron_leaf_owner_and_group(self):
        for uid, gid in ((1000, 112), (0, 111), (0, 0)):
            with self.subTest(uid=uid, gid=gid):
                os.chown(self.cron_root, uid, gid)
                result = probe._cron_spool_metadata(self.view)
                self.assertEqual(result["status"], "unqualified")
                self.assertEqual(result["diagnostic"]["path_category"], "cron_spool_root")
                self.assertEqual(result["diagnostic"]["expected"]["uid"], 0)

    def test_wrong_cron_leaf_mode(self):
        for mode in (0o0640, 0o0604, 0o0660, 0o0700, 0o4600):
            with self.subTest(mode=mode):
                self.cron_ubuntu.chmod(mode)
                result = probe._cron_spool_metadata(self.view)
                self.assertEqual(result["status"], "unqualified")
                self.assertEqual(result["diagnostic"]["path_category"], "cron_spool_ubuntu")

    def test_symlink_cron_leaf_is_metadata_drift_never_followed(self):
        self.cron_root.unlink()
        self.cron_root.symlink_to(self.config)
        result = probe._cron_spool_metadata(self.view)
        self.assertEqual(result["status"], "unqualified")
        self.assertEqual(result["diagnostic"]["observed"]["type"], "symlink")

    def test_hardlinked_cron_leaf_is_drift(self):
        os.link(self.cron_root, self.root / "cron-leaf-twin")
        result = probe._cron_spool_metadata(self.view)
        self.assertEqual(result["diagnostic"]["observed"]["links"], 2)
        self.assertEqual(result["status"], "unqualified")

    def test_missing_cron_leaf_is_visible(self):
        self.cron_root.unlink()
        result = probe._cron_spool_metadata(self.view)
        self.assertEqual(result["status"], "metadata_only")
        self.assertEqual(result["files"][0]["status"], "absent")

    def test_missing_cron_spool_is_visible(self):
        self.cron_root.unlink()
        self.cron_ubuntu.unlink()
        self.spool.rmdir()
        self.assertEqual(probe._cron_spool_metadata(self.view)["status"], "absent")

    def test_cron_parent_symlink_is_unqualified(self):
        saved = self.spool.with_name("fixture-original-crontabs")
        self.spool.rename(saved)
        self.spool.symlink_to(saved)
        result = probe._cron_spool_metadata(self.view)
        self.assertEqual(result["status"], "unqualified")
        self.assertEqual(result["diagnostic"]["path_category"], "cron_spool_parent")

    def test_cron_ancestor_group_write_is_never_authorized(self):
        (self.root / "var/spool/cron").chmod(0o0770)
        result = probe._cron_spool_metadata(self.view)
        self.assertEqual(result["status"], "unqualified")
        self.assertEqual(result["diagnostic"]["reason"], "group_or_other_writable")

    @unittest.skipUnless(os.getuid() == 0, "real UID mutation only inside Ubuntu root fixture")
    def test_cron_ancestor_must_be_root_even_when_core_trusts_ubuntu(self):
        os.chown(self.root / "var/spool/cron", 1000, 1000)
        result = probe._cron_spool_metadata(self.view)
        self.assertEqual(result["status"], "unqualified")
        self.assertEqual(result["diagnostic"]["allowed_uids"], [0])

    def test_cron_parent_replacement_during_stat_is_visible(self):
        original = os.stat
        changed = False

        def replace(path, *args, **kwargs):
            nonlocal changed
            if path == "crontabs" and not changed:
                changed = True
                self.spool.rename(self.spool.with_name("fixture-old-spool"))
                self.mkdir(probe.CRON_SPOOL, mode=0o1730, gid=self.cron_gid)
            return original(path, *args, **kwargs)

        with mock.patch.object(probe.os, "stat", side_effect=replace):
            result = probe._cron_spool_metadata(self.view)
        self.assertEqual(result["status"], "unqualified")
        self.assertEqual(result["error"], "input_changed_during_read")

    def test_optional_cron_cannot_swallow_deadline(self):
        self.view.deadline = 0
        with self.assertRaisesRegex(probe.ProbeError, "deadline_exceeded"):
            probe._cron_spool_metadata(self.view)

    def test_private_config_permissions_have_actionable_diagnostic(self):
        self.config.chmod(0o0640)
        with self.assertRaises(probe.ProbeError) as raised:
            probe.collect(self.view)
        diagnostic = raised.exception.diagnostic
        self.assertEqual(
            diagnostic["issue_id"], "rclone_config.rclone_config.private_group_or_other_access"
        )
        self.assertEqual(diagnostic["observed"]["mode"], "0640")
        self.assertEqual(diagnostic["allowed_uids"], sorted({self.uid, self.home_uid}))
        self.assertNotIn(SECRET, json.dumps(diagnostic))

    def test_group_write_elsewhere_still_blocks_core(self):
        (self.root / "opt/costflow").chmod(0o0775)
        with self.assertRaises(probe.ProbeError) as raised:
            probe.collect(self.view)
        self.assertEqual(raised.exception.diagnostic["stage"], "script_discovery")
        self.assertEqual(raised.exception.diagnostic["path_category"], "script_ancestor")
        self.assertEqual(raised.exception.diagnostic["reason"], "group_or_other_writable")

    def test_other_ownership_and_type_errors_have_stage_category(self):
        cases = (
            ("owner", (stat.S_IFREG | 0o600, 1, 1, 1, 999, 998, 1, 0, 0, 0), "owner_not_allowed"),
            (
                "link",
                (stat.S_IFREG | 0o600, 1, 1, 2, self.uid, self.gid, 1, 0, 0, 0),
                "single_link_required",
            ),
            (
                "type",
                (stat.S_IFDIR | 0o600, 1, 1, 1, self.uid, self.gid, 1, 0, 0, 0),
                "ordinary_file_required",
            ),
        )
        self.view.stage = "backup_metadata"
        for label, fields, reason in cases:
            with self.subTest(label=label), self.assertRaises(probe.ProbeError) as raised:
                self.view.safe(
                    os.stat_result(fields),
                    path="/opt/costflow/backups/hourly/costflow-20261003-120000.dump.zst",
                )
            self.assertEqual(raised.exception.diagnostic["path_category"], "backup_artifact")
            self.assertEqual(raised.exception.diagnostic["reason"], reason)

    def test_no_follow_leaf_io_error_has_stage_category_no_raw_text(self):
        self.config.unlink()
        self.config.symlink_to(self.dump)
        self.view.stage = "rclone_config"
        with self.assertRaises(probe.ProbeError) as raised:
            self.view.read("/home/ubuntu/.config/rclone/rclone.conf", private=True)
        self.assertEqual(
            raised.exception.diagnostic["issue_id"], "rclone_config.rclone_config.unavailable"
        )
        self.assertNotIn(str(self.root), json.dumps(raised.exception.diagnostic))

    def test_no_follow_ancestor_io_error_has_stage_category(self):
        path = self.root / "home/ubuntu/.config/rclone"
        old = path.with_name("fixture-old-config")
        path.rename(old)
        path.symlink_to(old)
        self.view.stage = "rclone_config"
        with self.assertRaises(probe.ProbeError) as raised:
            self.view.read("/home/ubuntu/.config/rclone/rclone.conf")
        self.assertEqual(
            raised.exception.diagnostic["issue_id"], "rclone_config.rclone_ancestor.unavailable"
        )

    def test_missing_optional_file_semantics_preserved(self):
        self.config.unlink()
        result = probe.collect(self.view)
        self.assertEqual(result["configs"], [])
        self.assertEqual(result["status"], "metadata_only")

    def test_diagnostic_vocabulary_never_emits_untrusted_strings(self):
        error = probe.ProbeError(SECRET, stage=SECRET, category=SECRET, reason=SECRET)
        self.assertEqual(str(error), "local_metadata_unavailable")
        self.assertNotIn(SECRET, json.dumps(error.diagnostic))

    def test_main_blocked_receipt_preserves_diagnostic_without_details(self):
        self.config.chmod(0o0644)
        output = io.StringIO()
        with (
            mock.patch.object(probe, "_preflight", return_value=self.view),
            mock.patch.object(probe.signal, "signal"),
            mock.patch.object(probe.signal, "setitimer"),
            mock.patch.object(probe.sys, "stdout", output),
        ):
            self.assertEqual(probe.main(), 1)
        record = json.loads(output.getvalue())
        self.assertEqual(record["diagnostic"]["stage"], "rclone_config")
        self.assertNotIn(SECRET, output.getvalue())


if __name__ == "__main__":
    unittest.main()
