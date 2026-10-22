"""Documentation release boundaries, using real disposable Git tags and no network."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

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
        return subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout.strip()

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
        (self.root / "scripts/sync_release_readme.py").write_text("# synthetic generator")
        events = []

        def finalize(**kwargs):
            events.append("finalize")
            return {"ready": True}

        def generate(args, **kwargs):
            events.append("generate")
            self.assertEqual(args[-3:], ["--refresh", "--expected-version", "2.4.9"])
            self.assertEqual(kwargs["cwd"], self.root.resolve())
            return subprocess.CompletedProcess(args, 0)

        with (
            patch.object(finalizer, "RELEASE_VERSION", "2.4.9"),
            patch.object(finalizer, "finalize_git_github", side_effect=finalize),
            patch.object(finalizer.subprocess, "run", side_effect=generate),
            redirect_stdout(io.StringIO()),
        ):
            args = [*self.finalizer_args(), "--readme-checkout", str(self.root)]
            self.assertEqual(finalizer.main(args), 0)
        self.assertEqual(events, ["finalize", "generate"])


if __name__ == "__main__":
    unittest.main()
