"""Offline permission diagnosis; the original approved source is immutable."""

import hashlib
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scripts import ops_backup_metadata as probe

ROOT = Path(__file__).resolve().parents[1]
COMMAND = ROOT / "docs/ops_backup_permission_diagnostic.command.txt"
FIELDS = "%n|uid=%u|gid=%g|mode=%a|type=%F\\n"
TARGETS = (
    "/",
    "/opt",
    "/opt/costflow",
    "/opt/supabase",
    "/home",
    "/home/ubuntu",
    "/etc",
    "/etc/cron.d",
    "/var",
    "/var/spool",
    "/var/spool/cron",
    "/var/spool/cron/crontabs",
    "/root",
    "/root/.config",
    "/root/.config/rclone",
    "/root/.config/rclone/rclone.conf",
    "/home/ubuntu/.config",
    "/home/ubuntu/.config/rclone",
    "/home/ubuntu/.config/rclone/rclone.conf",
    "/etc/costflow-host-inventory",
    "/etc/costflow-host-inventory/recovery-metadata.json",
    "/opt/costflow/backups",
    "/opt/costflow/backups/hourly",
    "/opt/costflow/backups/daily",
    "/opt/supabase/backups",
    "/opt/supabase/backups/hourly",
    "/opt/supabase/backups/daily",
    "/home/ubuntu/backups",
    "/var/spool/cron/crontabs/root",
    "/var/spool/cron/crontabs/ubuntu",
    "/opt/costflow/backup.sh",
    "/opt/costflow/onedrive-upload.sh",
    "/opt/supabase/backup.sh",
    "/home/ubuntu/cf-backup.sh",
)


class PermissionDiagnosisTests(unittest.TestCase):
    def test_approved_source_and_owner_packet_unchanged(self):
        expected = {
            "scripts/ops_backup_metadata.py": "c3b1b483334fbad2d8e0c07050240f1b444c3483d5b8ca34f254d66b6f9e61d9",
            "scripts/ops_backup_metadata_delivery.py": "0a494e590c0c1b518bc34686a26cd84f384bf3738438903714f8d4a4e830e85c",
            "docs/rehearsal/owner-backup-metadata-delivery-20261003/costflow-backup-metadata-owner-20261003.py": "1cf0f689d2c6be28f5474883f8c05f16181c33b664cc9fa6c13de002abda5339",
            "docs/CostFlow-本机备份检查-一次性操作说明-20261003.txt": "7135dc8ed68cf34d1c83d90367af07f11078e5dbbe6a8fc2bff2ec378180c82d",
            "docs/ops_backup_metadata_owner.command.txt": "63777288b771376aaeecd3e53857250addd5ea23996684c6585eff533c472595",
            "docs/ops_backup_metadata_owner.scope.json": "08d66e04e3647160e38064063e4bb168eba66afab3ea7e0e16797d14c7986fd1",
        }
        for path, digest in expected.items():
            with self.subTest(path=path):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)

    def test_collector_accepts_ordinary_ubuntu_uid_when_in_derived_allowlist(self):
        view = probe.LocalView(owners={0, 1000})
        for uid, mode, directory, private in [
            (1000, 0o40750, True, False),
            (1000, 0o100755, False, False),
            (1000, 0o100600, False, True),
            (0, 0o40755, True, False),
        ]:
            with self.subTest(uid=uid, mode=oct(mode)):
                view.safe(SimpleNamespace(st_uid=uid, st_mode=mode, st_nlink=1), directory, private)

    def test_root_only_runtime_reader_rejects_ubuntu_but_collector_reader_accepts(self):
        info = SimpleNamespace(st_uid=1000, st_mode=0o40750, st_nlink=1)
        with self.assertRaisesRegex(probe.ProbeError, "unsafe_ownership_or_mode"):
            probe.LocalView().safe(info, directory=True)
        probe.LocalView(owners={0, 1000}).safe(info, directory=True)

    def test_common_modes_and_non_ubuntu_service_uid_share_the_opaque_error(self):
        view = probe.LocalView(owners={0, 1000})
        cases = [
            (0, 0o41730, True, False),
            (1000, 0o40775, True, False),
            (1000, 0o100644, False, True),
            (998, 0o100600, False, True),
            (999, 0o100600, False, False),
        ]
        for uid, mode, directory, private in cases:
            with self.subTest(uid=uid, mode=oct(mode)):
                with self.assertRaisesRegex(probe.ProbeError, "unsafe_ownership_or_mode"):
                    view.safe(
                        SimpleNamespace(st_uid=uid, st_mode=mode, st_nlink=1), directory, private
                    )

    def test_ubuntu_spool_layout_blocks_even_without_cron_files(self):
        with tempfile.TemporaryDirectory(prefix="cf-spool-mode-test-") as temp:
            root = Path(temp)
            root.chmod(0o700)
            spool = root / "var/spool/cron/crontabs"
            spool.mkdir(mode=0o700, parents=True)
            spool.chmod(0o1730)
            view = probe.LocalView(str(root), owners={os.getuid()})
            with mock.patch.object(view, "read", wraps=view.read) as read:
                with self.assertRaisesRegex(probe.ProbeError, "unsafe_ownership_or_mode"):
                    probe._cron(view, [])
            # The failing optional path is examined even when its leaf is absent.
            self.assertTrue(
                any(call.args[0] == "/var/spool/cron/crontabs/root" for call in read.call_args_list)
            )
            self.assertFalse((spool / "root").exists())

    def test_one_short_fixed_metadata_command_has_no_content_or_mutation_options(self):
        data = COMMAND.read_bytes()
        self.assertLessEqual(len(data), 900)
        self.assertEqual(data.count(b"\n"), 1)
        args = shlex.split(data.decode())
        self.assertEqual(args[:3], ["sudo", "-n", "/usr/bin/env"])
        self.assertEqual(
            args[3:11],
            [
                "-i",
                "LANG=C",
                "LC_ALL=C",
                "/usr/bin/timeout",
                "--signal=TERM",
                "--kill-after=2s",
                "10s",
                "/usr/bin/stat",
            ],
        )
        self.assertEqual(args[11], "--printf=" + FIELDS)
        self.assertEqual(args[12], "--")
        self.assertEqual(tuple(args[13:]), TARGETS)
        self.assertNotIn("--dereference", args)
        self.assertNotIn("--file-system", args)
        self.assertNotIn("%N", FIELDS)
        self.assertNotIn("%U", FIELDS)
        self.assertNotIn("%G", FIELDS)
        self.assertTrue(all(not path.endswith((".dump", ".env", ".sql")) for path in TARGETS))

    def test_native_stat_outputs_only_fixture_metadata_and_never_leaf_symlink_target(self):
        sentinel = "SYNTHETIC-CREDENTIAL-AND-LINK-TARGET-DO-NOT-RETURN"
        with tempfile.TemporaryDirectory(prefix="cf-stat-metadata-test-") as temp:
            root = Path(temp)
            config = root / "rclone.conf"
            config.write_text('token="' + sentinel + '"\n')
            config.chmod(0o644)
            private_target = root / sentinel
            private_target.write_text(sentinel)
            link = root / "known-link"
            link.symlink_to(private_target)
            before = [config.stat(), private_target.stat(), link.lstat()]
            result = subprocess.run(
                [
                    "/usr/bin/stat",
                    "--printf=" + FIELDS,
                    "--",
                    str(config),
                    str(link),
                    str(root / "missing-fixed-name"),
                ],
                capture_output=True,
                text=True,
                env={"LANG": "C", "LC_ALL": "C"},
                timeout=5,
            )
            self.assertEqual(result.returncode, 1)
            self.assertNotIn(sentinel, result.stdout + result.stderr)
            self.assertIn("mode=644", result.stdout)
            self.assertIn("type=symbolic link", result.stdout)
            after = [config.stat(), private_target.stat(), link.lstat()]
            for a, b in zip(before, after, strict=True):
                self.assertEqual(
                    (a.st_mode, a.st_size, a.st_mtime_ns, a.st_ctime_ns),
                    (b.st_mode, b.st_size, b.st_mtime_ns, b.st_ctime_ns),
                )


if __name__ == "__main__":
    unittest.main()
