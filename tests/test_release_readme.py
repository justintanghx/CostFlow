"""Documentation release boundaries, using real disposable Git tags and no network."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import publish_release_readme as publisher
from scripts import release_226_finalize as finalizer
from scripts import sync_release_readme as docs


class ReleaseReadmeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "costflow").mkdir()
        (self.root / "docs/assets").mkdir(parents=True)
        (self.root / "docs/releases").mkdir()
        for path in docs.READMES.values():
            (self.root / path).write_text(
                "# Example\n<!-- release:start -->\n<!-- release:end -->\n"
                "```mermaid\nflowchart LR\n A --> B\n```\n"
                "<!-- highlights:start -->\n<!-- highlights:end -->\n",
                encoding="utf-8",
            )
        for path in docs.REVIEW_PATHS:
            if path.endswith(".svg"):
                (self.root / path).write_text("<svg/>", encoding="utf-8")
        self.git("init", "-q")
        self.git("config", "user.email", "example@example.invalid")
        self.git("config", "user.name", "Synthetic Test")
        self.add_release("2.4.9")

    def git(self, *args):
        result = subprocess.run(
            ["git", *args], cwd=self.root, check=False, capture_output=True, text=True
        )
        if result.returncode:
            raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    def add_release(self, version, *, source_version=None):
        (self.root / "costflow/__init__.py").write_text(
            f'__version__ = "{source_version or version}"\n', encoding="utf-8"
        )
        self.git("add", ".")
        self.git("commit", "-qm", f"Synthetic release {version}")
        self.git("tag", f"v{version}")
        review = {
            "version": version,
            "highlights": {"en": [f"Synthetic feature {version}"], "zh-CN": [f"示例功能 {version}"]},
            "source_paths": ["costflow/__init__.py"],
            "review_sha256": docs.review_digests(self.root),
        }
        (self.root / f"docs/releases/{version}.json").write_text(
            json.dumps(review, ensure_ascii=False), encoding="utf-8"
        )

    def feed(self, version="2.4.9"):
        return {"Assets": [{
            "PackageId": "CostFlow", "Type": "Full", "Version": version,
            "FileName": f"CostFlow-{version}-abc-full.nupkg", "SHA256": "a" * 64, "Size": 123,
        }]}

    def test_github_installation_links_only_to_available_release_files(self):
        review_path = self.root / "docs/releases/2.4.9.json"
        review = json.loads(review_path.read_text(encoding="utf-8"))
        review["distribution"] = "github"
        review_path.write_text(json.dumps(review), encoding="utf-8")
        state = docs.state_from_feed(self.root, self.feed(), "2.4.9")
        for homepage in docs.render(self.root, state).values():
            self.assertIn("(docs/GITHUB_INSTALL.md)", homepage)
            self.assertIn("(https://github.com/justintanghx/CostFlow/releases/tag/v2.4.9)", homepage)
            self.assertNotIn("myqcloud.com", homepage)

    def test_published_update_is_idempotent_and_check_detects_block_drift(self):
        state = docs.state_from_feed(self.root, self.feed(), "2.4.9")
        self.assertEqual(len(docs.update(self.root, state, check=False)), 3)
        self.assertEqual(docs.update(self.root, state, check=False), [])
        self.assertEqual(docs.update(self.root, state, check=True), [])
        path = self.root / "README.md"
        path.write_text(path.read_text(encoding="utf-8").replace("2.4.9", "0.0.1"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "stale"):
            docs.update(self.root, state, check=True)

    def test_candidate_does_not_become_published_until_feed_and_tag_agree(self):
        old = docs.state_from_feed(self.root, self.feed(), "2.4.9")
        docs.update(self.root, old, check=False)
        self.add_release("2.4.10")
        with self.assertRaisesRegex(ValueError, "expected 2.4.10"):
            docs.state_from_feed(self.root, self.feed(), "2.4.10")
        self.assertIn("2.4.9", (self.root / docs.STATE_PATH).read_text())
        new = docs.state_from_feed(self.root, self.feed("2.4.10"), "2.4.10")
        docs.update(self.root, new, check=False)
        for path in docs.READMES.values():
            text = (self.root / path).read_text(encoding="utf-8")
            self.assertIn("CostFlow-Full-Setup-2.4.10.exe", text)
            self.assertIn("2.4.10", text)
            self.assertNotIn("2.4.9", text)
        self.assertEqual(docs.update(self.root, new, check=False), [])
        with self.assertRaisesRegex(ValueError, "downgrade"):
            docs.state_from_feed(self.root, self.feed(), "2.4.9")

    def test_tagged_application_version_must_match_feed(self):
        self.add_release("2.4.10", source_version="2.4.11")
        with self.assertRaisesRegex(ValueError, "tagged application version"):
            docs.state_from_feed(self.root, self.feed("2.4.10"), "2.4.10")

    def test_missing_review_and_changed_art_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "review required"):
            docs.load_review(self.root, "2.4.10")
        (self.root / "docs/assets/costflow-overview.svg").write_text("<svg>changed</svg>")
        with self.assertRaisesRegex(ValueError, "diagrams changed"):
            docs.load_review(self.root, "2.4.9")

    def test_marker_errors_cannot_write_partial_output(self):
        state = docs.state_from_feed(self.root, self.feed(), "2.4.9")
        path = self.root / "README.zh-CN.md"
        path.write_text(path.read_text(encoding="utf-8").replace("<!-- highlights:end -->", ""), encoding="utf-8")
        before = (self.root / "README.md").read_bytes()
        with self.assertRaisesRegex(ValueError, "marker pair"):
            docs.update(self.root, state, check=False)
        self.assertEqual((self.root / "README.md").read_bytes(), before)
        self.assertFalse((self.root / docs.STATE_PATH).exists())

    def test_duplicate_full_package_is_rejected(self):
        feed = self.feed()
        feed["Assets"].append(dict(feed["Assets"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            docs.state_from_feed(self.root, feed, "2.4.9")

    def test_candidate_copy_review_can_coexist_with_previous_release_blocks(self):
        state = docs.state_from_feed(self.root, self.feed(), "2.4.9")
        docs.update(self.root, state, check=False)
        path = self.root / "README.md"
        path.write_text(path.read_text(encoding="utf-8") + "Candidate wording\n", encoding="utf-8")
        self.add_release("2.4.10")
        docs.load_review(self.root, "2.4.10")
        self.assertEqual(docs.update(self.root, state, check=True, review_body=False), [])
        with self.assertRaisesRegex(ValueError, "diagrams changed"):
            docs.update(self.root, state, check=True)

    def finalizer_args(self):
        return [
            "--prepared", "prepared.json", "--feed-readback", "feed.json",
            "--canary", "canary.json", "--floor", "floor.json",
            "--checkout", str(self.root / "frozen"), "--output-dir", "output",
            "--apply", "--confirm", "synthetic confirmation",
        ]

    def test_apply_requires_separate_documentation_checkout_before_external_effects(self):
        with patch.object(finalizer, "finalize_git_github") as finalize, redirect_stderr(io.StringIO()):
            self.assertEqual(finalizer.main(self.finalizer_args()), 1)
            finalize.assert_not_called()
            same = [*self.finalizer_args(), "--readme-checkout", str(self.root / "frozen")]
            self.assertEqual(finalizer.main(same), 1)
            finalize.assert_not_called()

    def test_apply_generates_documentation_after_product_finalization(self):
        (self.root / "scripts").mkdir()
        (self.root / "scripts/publish_release_readme.py").write_text("# synthetic publisher")
        events = []

        def finalize(**kwargs):
            events.append("finalize")
            return {"ready": True}

        def generate(args, **kwargs):
            events.append("generate")
            self.assertEqual(args[1:3], ["-m", "scripts.publish_release_readme"])
            self.assertEqual(args[3:5], ["--checkout", str(self.root.resolve())])
            self.assertEqual(args[-5:], ["--apply", "--expected-version", "2.4.9",
                                        "--verification-receipt", str(Path("feed.json").resolve())])
            self.assertEqual(kwargs["cwd"], Path(finalizer.__file__).resolve().parents[1])
            return subprocess.CompletedProcess(args, 0)

        with (
            patch.object(finalizer, "RELEASE_VERSION", "2.4.9"),
            patch.object(finalizer, "finalize_git_github", side_effect=finalize),
            patch.object(docs, "load_review", return_value={}),
            patch.object(finalizer.subprocess, "run", side_effect=generate),
            redirect_stdout(io.StringIO()),
        ):
            args = [*self.finalizer_args(), "--readme-checkout", str(self.root)]
            self.assertEqual(finalizer.main(args), 0)
        self.assertEqual(events, ["finalize", "generate"])

    def test_tagged_editorial_import_leaves_product_source_on_main(self):
        base = self.git("rev-parse", "HEAD")
        path = self.root / "README.md"
        path.write_text(path.read_text(encoding="utf-8") + "Released wording\n", encoding="utf-8")
        self.add_release("2.4.10")
        self.git("add", "docs/releases/2.4.10.json")
        self.git("commit", "-qm", "review synthetic release")
        self.git("tag", "-f", "v2.4.10")
        self.git("switch", "-qc", "docs", base)
        self.git("update-ref", "refs/remotes/origin/main", base)
        changed = publisher.stage_tagged_editorial(self.root, "2.4.10", apply=True)
        self.assertIn("README.md", changed)
        self.assertIn("docs/releases/2.4.10.json", changed)
        self.assertIn("Released wording", path.read_text(encoding="utf-8"))
        self.assertIn('"2.4.9"', (self.root / "costflow/__init__.py").read_text())
        docs.load_review(self.root, "2.4.10")

    def test_tagged_editorial_import_rejects_main_conflict(self):
        base = self.git("rev-parse", "HEAD")
        path = self.root / "README.md"
        path.write_text(path.read_text(encoding="utf-8") + "Release wording\n", encoding="utf-8")
        self.add_release("2.4.10")
        self.git("add", "docs/releases/2.4.10.json")
        self.git("commit", "-qm", "review synthetic release")
        self.git("tag", "-f", "v2.4.10")
        self.git("switch", "-qc", "docs", base)
        path.write_text(path.read_text(encoding="utf-8") + "Main wording\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git("commit", "-qm", "Concurrent main edit")
        self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD"))
        with self.assertRaisesRegex(ValueError, "both changed README.md"):
            publisher.stage_tagged_editorial(self.root, "2.4.10", apply=True)
        self.assertIn("Main wording", path.read_text(encoding="utf-8"))

    def test_future_release_publication_dry_run_has_no_remote_write(self):
        old = docs.state_from_feed(self.root, self.feed(), "2.4.9")
        docs.update(self.root, old, check=False)
        self.git("add", ".")
        self.git("commit", "-qm", "Published synthetic homepage")
        self.git("branch", "-M", "main")
        main_commit = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", main_commit)
        self.git("switch", "-qc", "release")
        path = self.root / "README.md"
        path.write_text(path.read_text(encoding="utf-8") + "Release wording\n", encoding="utf-8")
        self.add_release("2.4.10")
        self.git("add", "docs/releases/2.4.10.json")
        self.git("commit", "-qm", "Reviewed synthetic release")
        self.git("tag", "-f", "v2.4.10")
        self.git("switch", "main")

        real_git = publisher.git

        def local_git(root, *args, **kwargs):
            if args[0] == "fetch":
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            return real_git(root, *args, **kwargs)

        def local_ref(root, ref):
            if ref == "refs/heads/main":
                ref = "refs/remotes/origin/main"
            return self.git("rev-parse", ref)

        with (
            patch.object(publisher, "verified_origin"),
            patch.object(publisher, "git", side_effect=local_git),
            patch.object(publisher, "remote_ref", side_effect=local_ref),
            patch.object(docs, "read_official_feed", return_value=self.feed("2.4.10")),
            patch.object(docs, "verify_installer"),
            redirect_stdout(io.StringIO()),
        ):
            result = publisher.publish(self.root, "2.4.10", apply=False)
        self.assertEqual(result, "dry_run")
        self.assertEqual(self.git("rev-parse", "HEAD"), main_commit)
        self.assertEqual(self.git("rev-parse", "refs/remotes/origin/main"), main_commit)
        self.assertIn("2.4.9", path.read_text(encoding="utf-8"))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_full_package_requires_trusted_evidence_without_automatic_download(self):
        body = b"synthetic package bytes"
        digest = hashlib.sha256(body).hexdigest()
        state = {
            "version": "2.4.9",
            "full_package": {
                "name": f"CostFlow-2.4.9-{digest[:12]}-full.nupkg",
                "sha256": digest,
                "size": len(body),
            },
        }
        with patch.object(docs.urllib.request, "urlopen") as request:
            with self.assertRaisesRegex(ValueError, "trusted verification receipt"):
                docs.verify_full_package(state)
            request.assert_not_called()

    def test_default_install_block_exposes_only_full_setup(self):
        state = docs.state_from_feed(self.root, self.feed(), "2.4.9")
        for language, text in zip(docs.READMES, docs.render(self.root, state).values(), strict=True):
            block = docs.block_pattern("release").search(text).group()
            self.assertEqual(block.count("CostFlow-Full-Setup-2.4.9.exe"), 1)
            self.assertNotIn("Portable", block)
            self.assertNotIn("CostFlow-win-Setup", block)
            self.assertIn("in-app update" if language == "en" else "软件内的更新", block)

    def reviewed_merge(self):
        self.git("add", ".")
        self.git("commit", "-qm", "Baseline review")
        base = self.git("rev-parse", "HEAD")
        self.git("switch", "-qc", "signed16")
        (self.root / "costflow/__init__.py").write_text('__version__ = "2.4.16"\n')
        self.git("commit", "-qam", "Signed product source")
        signed = self.git("rev-parse", "HEAD")
        self.git("tag", "v2.4.16")
        self.git("switch", "-qc", "main16", base)
        (self.root / "AGENTS.md").write_text("Main operating contract\n")
        self.git("add", "AGENTS.md")
        self.git("commit", "-qm", "Prior main documentation")
        prior = self.git("rev-parse", "HEAD")
        self.git("merge", "--no-ff", "--no-commit", signed)
        review = {
            "version": "2.4.16", "highlights": {"en": ["Reviewed repair"], "zh-CN": ["已复核修复"]},
            "source_paths": ["costflow/__init__.py"], "review_sha256": docs.review_digests(self.root),
        }
        (self.root / "docs/releases/2.4.16.json").write_text(json.dumps(review), encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "Reviewed normal merge")
        merge = self.git("rev-parse", "HEAD")
        proof = {
            "schema": "costflow.reviewed_main_resolution.v1", "reviewed": True,
            "authority": "explicit_release_coordinator_review", "signed_commit": signed,
            "prior_main": prior, "merge_commit": merge, "files": {},
        }
        for path in publisher.REVIEW_MERGE_PATHS:
            proof["files"][path] = {
                "source_entry": self.git("ls-tree", signed, "--", path),
                "prior_entry": self.git("ls-tree", prior, "--", path),
                "resolved_entry": self.git("ls-tree", merge, "--", path),
                "review_basis": "Synthetic exact-blob coordinator review",
            }
        resolution = self.root / ".git/resolution.json"
        resolution.write_text(json.dumps(proof), encoding="utf-8")
        return {"version": "2.4.16", "source_commit": signed}, merge, resolution, proof

    def test_review_commit_accepts_only_exact_coordinator_bound_merge(self):
        state, merge, resolution, proof = self.reviewed_merge()
        publisher.verify_review_commit(self.root, state, merge, resolution)
        proof["files"]["README.md"]["resolved_entry"] = "forged blob"
        resolution.write_text(json.dumps(proof))
        with self.assertRaisesRegex(ValueError, "differs from Git"):
            publisher.verify_review_commit(self.root, state, merge, resolution)
        proof["reviewed"] = False
        resolution.write_text(json.dumps(proof))
        with self.assertRaisesRegex(ValueError, "coordinator-approved"):
            publisher.verify_review_commit(self.root, state, merge, resolution)

    def test_review_commit_rejects_runtime_change_even_with_matching_metadata(self):
        state, merge, resolution, proof = self.reviewed_merge()
        (self.root / "costflow/__init__.py").write_text('__version__ = "0.0.0"\n')
        self.git("add", ".")
        tree = self.git("write-tree")
        bad = self.git("commit-tree", tree, "-p", proof["prior_main"], "-p", state["source_commit"], "-m", "Bad shipping merge")
        proof["merge_commit"] = bad
        resolution.write_text(json.dumps(proof))
        with self.assertRaisesRegex(ValueError, "shipping content"):
            publisher.verify_review_commit(self.root, state, bad, resolution)

    def test_documentation_successor_requires_exact_three_paths_and_single_parent(self):
        state, merge, resolution, proof = self.reviewed_merge()
        for path in publisher.GENERATED:
            target = self.root / path
            target.write_text(target.read_text(encoding="utf-8") + "\n" if target.exists() else "{}\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "Three generated files")
        successor = self.git("rev-parse", "HEAD")
        publisher.verify_documentation_commit(self.root, successor, merge)
        (self.root / "AGENTS.md").write_text("Unrelated change\n")
        self.git("commit", "-qam", "Extra path")
        with self.assertRaisesRegex(ValueError, "exactly three"):
            publisher.verify_documentation_commit(self.root, self.git("rev-parse", "HEAD"), merge)

    def test_review_mode_dry_run_uses_main_review_without_tag_editorial_or_remote_write(self):
        state, merge, resolution, proof = self.reviewed_merge()
        self.git("update-ref", "refs/remotes/origin/main", merge)
        real_git = publisher.git

        def local_git(root, *args, **kwargs):
            if args[0] == "fetch":
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            return real_git(root, *args, **kwargs)

        with (
            patch.object(publisher, "verified_origin"), patch.object(publisher, "check_workflows"),
            patch.object(publisher, "check_remote_tag"), patch.object(publisher, "git", side_effect=local_git),
            patch.object(publisher, "remote_ref", return_value=merge),
            patch.object(docs, "read_official_feed", return_value=self.feed("2.4.16")),
            patch.object(docs, "verify_installer"),
            patch.object(publisher, "stage_tagged_editorial") as tagged, redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(publisher.publish(self.root, "2.4.16", apply=False, review_commit=merge, review_resolution=resolution), "dry_run")
            tagged.assert_not_called()
        self.assertEqual(self.git("rev-parse", "HEAD"), merge)
        self.assertEqual(self.git("status", "--porcelain"), "")


if __name__ == "__main__":
    unittest.main()
