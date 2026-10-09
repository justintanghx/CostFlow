"""Offline preparation contracts; no Docker, PostgreSQL, crypto or Actions run."""
import contextlib
import copy
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from scripts import synthetic_encrypted_pg_restore_probe as probe


class PreparationContracts(unittest.TestCase):
    def test_plan_has_no_activation(self):
        with patch.object(probe, "run", side_effect=AssertionError("activation")), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(probe.main([]), 0)
        record = json.loads(output.getvalue())
        self.assertFalse(record["actions_started"])
        self.assertTrue(record["original_headroom_gate"])
        self.assertEqual((record["work_seconds"], record["total_seconds"], record["job_minutes"]), (180, 300, 10))

    def test_only_existing_exact_hash_blocks_are_selected(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "subset.lock"
            probe.prepare_lock(output)
            original, selected = probe.cloud_dev.LOCK.read_text(), output.read_text()
            names = re.findall(r"(?m)^([a-z0-9-]+)==", selected)
            self.assertEqual(names, list(probe.DEPENDENCIES))
            for name in names:
                block = re.search(r"(?m)^" + name + r"==[^\n]*(?:\n[ \t]+[^\n]*)*", original)[0]
                self.assertIn(block, selected)
                self.assertIn("--hash=sha256:", block)
            with self.assertRaises(FileExistsError):
                probe.prepare_lock(output)

    def test_existing_runtime_versions_match_subset(self):
        probe.installed_dependencies()

    def hosted_identity(self):
        return {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
                "GITHUB_REPOSITORY": "justintanghx/CostFlow", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
                "GITHUB_REF": probe.BRANCH, "GITHUB_SHA": "a" * 40, "GITHUB_WORKFLOW_SHA": "a" * 40,
                "GITHUB_WORKFLOW_REF": probe.WORKFLOW, "GITHUB_RUN_ID": "123456"}

    def test_exact_first_attempt_hosted_identity(self):
        with patch.dict(os.environ, self.hosted_identity(), clear=True):
            self.assertEqual(probe.identity("a" * 40)["run_id"], "123456")

    def test_identity_changes_block_before_mutation(self):
        for key, value in (("GITHUB_RUN_ATTEMPT", "2"), ("GITHUB_SHA", "b" * 40), ("GITHUB_WORKFLOW_REF", "main"),
                           ("RUNNER_ENVIRONMENT", "self-hosted"), ("GITHUB_REF", "refs/heads/main"), ("GITHUB_RUN_ID", "../../secret")):
            with self.subTest(key=key), patch.dict(os.environ, self.hosted_identity() | {key: value}, clear=True), \
                 patch.object(probe, "source_check", side_effect=AssertionError("mutation boundary")):
                with self.assertRaisesRegex(ValueError, "reviewed-first-attempt-hosted-only"):
                    probe.run(SimpleNamespace(source_commit="a" * 40))

    def test_confirmation_blocks_before_source_or_resource_operations(self):
        for confirm, included in (("", True), (probe.CONFIRM, False)):
            with patch.dict(os.environ, self.hosted_identity(), clear=True), patch.object(probe, "source_check", side_effect=AssertionError("mutation boundary")):
                with self.assertRaisesRegex(ValueError, "separate-source-budget-execution-approval-required"):
                    probe.run(SimpleNamespace(source_commit="a" * 40, confirm=confirm, included_budget_confirmed=included))

    def test_source_commit_tree_and_clean_set_are_exact(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def git(*argv):
                return subprocess.check_output(["git", *argv], cwd=root, text=True, stderr=subprocess.DEVNULL).strip()
            git("init", "--quiet")
            git("-c", "user.name=Offline Contract", "-c", "user.email=contract@example.invalid", "commit", "--quiet", "--allow-empty", "-m", "fixture")
            commit, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
            with patch.object(probe, "ROOT", root):
                probe.source_check(commit, tree)
                with self.assertRaisesRegex(ValueError, "source-binding-rejected"):
                    probe.source_check("f" * 40, tree)
                with self.assertRaisesRegex(ValueError, "source-binding-rejected"):
                    probe.source_check(commit, "f" * 40)
                (root / "untracked").write_text("synthetic")
                with self.assertRaisesRegex(ValueError, "source-binding-rejected"):
                    probe.source_check(commit, tree)

    def test_predefined_oracle_rejects_each_dimension(self):
        probe.matched(copy.deepcopy(probe.ORACLE))
        for key, value in (("rows", 2), ("amount", "24.99"), ("records", []), ("indexes", ["probe_ledger_pkey"]), ("owner", "postgres"), ("reader_select", False), ("reader_insert", True)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "synthetic-oracle-mismatch"):
                probe.matched(probe.ORACLE | {key: value})

    def test_failed_cleanup_timeout_or_source_drift_cannot_qualify(self):
        record = {"status": "work_passed", "source": {"clean_after": True}}
        self.assertTrue(probe.qualified(record, True, True))
        self.assertFalse(probe.qualified(record, False, True))
        self.assertFalse(probe.qualified(record, True, False))
        self.assertFalse(probe.qualified(record | {"status": "failed"}, True, True))
        self.assertFalse(probe.qualified(record | {"source": {"clean_after": False}}, True, True))

    def test_image_absence_requires_specific_daemon_evidence(self):
        self.assertTrue(probe.image_missing(SimpleNamespace(returncode=1, stderr="Error response from daemon: No such image: " + probe.PG)))
        self.assertFalse(probe.image_missing(SimpleNamespace(returncode=1, stderr="permission denied")))
        self.assertFalse(probe.image_missing(SimpleNamespace(returncode=0, stderr="")))

    def test_archive_corruption_cannot_install_a_tool(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(probe.urllib.request, "urlopen", return_value=contextlib.nullcontext(io.BytesIO(b"corrupt"))):
            output = Path(folder) / "tools"
            with self.assertRaisesRegex(ValueError, "tool-archive-binding"):
                probe.tools(output, lambda: None)
            self.assertEqual(list(output.iterdir()), [])

    def test_literal_cleanup_accepts_producer_pair(self):
        with tempfile.TemporaryDirectory() as folder:
            private = Path(folder) / "private"
            (private / "encrypted").mkdir(parents=True, mode=0o700)
            final = private / "encrypted" / ("bundle-" + "a" * 64 + ".tar.age")
            final.write_bytes(b"inert fixture")
            final.with_name(final.name + ".partial").hardlink_to(final)
            self.assertTrue(probe.remove_private(private, "a" * 64))
            self.assertFalse(private.exists())

    def test_cleanup_preserves_unknown_file(self):
        with tempfile.TemporaryDirectory() as folder:
            private = Path(folder) / "private"
            private.mkdir(mode=0o700)
            unknown = private / "unknown"
            unknown.write_text("inert")
            self.assertFalse(probe.remove_private(private))
            self.assertTrue(unknown.exists())

    def test_cleanup_preserves_symlink_and_unowned_hardlink(self):
        for linked in (False, True):
            with self.subTest(hardlink=linked), tempfile.TemporaryDirectory() as folder:
                private = Path(folder) / "private"
                (private / "tools").mkdir(parents=True, mode=0o700)
                outside = Path(folder) / "outside"
                outside.write_text("keep")
                leaf = private / "tools/age"
                leaf.hardlink_to(outside) if linked else leaf.symlink_to(outside)
                self.assertFalse(probe.remove_private(private))
                self.assertEqual(outside.read_text(), "keep")
                self.assertTrue(leaf.exists())

    def test_workflow_is_one_manual_fixed_vm_job_with_small_report(self):
        text = (probe.ROOT / ".github/workflows/native-minimum-diagnostic.yml").read_text()
        workflow = yaml.load(text, Loader=yaml.BaseLoader)
        self.assertEqual(list(workflow["on"]), ["workflow_dispatch"])
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(len(workflow["jobs"]), 1)
        job = workflow["jobs"]["synthetic_restore"]
        self.assertEqual((job["runs-on"], job["timeout-minutes"]), ("ubuntu-24.04", "10"))
        self.assertNotIn("container", job)
        self.assertIn(probe.BRANCH, job["if"])
        self.assertIn("github.run_attempt == 1", job["if"])
        self.assertIn("github.workflow_sha == github.sha", job["if"])
        self.assertNotIn("secrets.", text.lower())
        self.assertIn("--retries 0", text)
        self.assertIn("--no-deps --require-hashes --only-binary=:all:", text)
        uploads = [s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0]["with"]["retention-days"], "1")
        self.assertEqual(uploads[0]["with"]["path"], "${{ runner.temp }}/synthetic-restore-report/safe-summary.json")
        for step in job["steps"]:
            if "uses" in step:
                self.assertRegex(step["uses"], r"@[0-9a-f]{40}$")
            self.assertIn("timeout-minutes", step)

    def test_failed_workflow_terminal_revokes_positive_report(self):
        workflow = yaml.load((probe.ROOT / ".github/workflows/native-minimum-diagnostic.yml").read_text(), Loader=yaml.BaseLoader)
        step = next(s for s in workflow["jobs"]["synthetic_restore"]["steps"] if s["name"].startswith("Require bounded"))
        code = step["run"].split("<<'PY'\n", 1)[1].split("\nPY", 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            report_dir = Path(folder) / "synthetic-restore-report"
            report_dir.mkdir(mode=0o700)
            report = report_dir / "safe-summary.json"
            record = {"source": {"commit": "a" * 40, "tree": "b" * 40}, "run_identity": {"run_id": "123", "run_attempt": "1"},
                      "status": "passed", "synthetic_encrypted_restore_qualified": True, "real_backup_restore_qualified": False, "cleanup": {"complete": True}}
            report.write_text(json.dumps(record))
            e = {"RUNNER_TEMP": folder, "CF_SOURCE_COMMIT": "a" * 40, "CF_SOURCE_TREE": "b" * 40, "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", "CF_PROBE_OUTCOME": "failure"}
            with patch.dict(os.environ, e, clear=True):
                exec(compile(code, "workflow-report", "exec"), {})
            actual = json.loads(report.read_text())
            self.assertFalse(actual["synthetic_encrypted_restore_qualified"])
            self.assertEqual(actual["status"], "failed")


if __name__ == "__main__":
    unittest.main()
