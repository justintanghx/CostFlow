"""Focused no-DB/no-Docker checks for the new portable component wiring."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import restore_component_profile as profile

ROOT = Path(__file__).resolve().parents[1]
BASE = "12282c3df25372aa21cd85d4205033948f4fd499"
SUPPORT = ROOT / profile.SUPPORT


def source_bytes(name):
    return subprocess.check_output(["git", "-C", str(ROOT), "show", BASE + ":" + name])


class ProfileChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("checkout", "source", "backend", "runtime", "deps", "identity", "private"):
            (self.root / name).mkdir(mode=0o700)
        self.args = argparse.Namespace(source_root=self.root/"source", backend_root=self.root/"backend",
            runtime_root=self.root/"runtime", deps_root=self.root/"deps", identity_root=self.root/"identity",
            state_root=self.root/"private"/"new-run", build_context=[], expected_commit=None, expected_tree=None)

    def test_default_runtime_and_locks_unchanged(self):
        actual = json.loads((ROOT/"requirements/cloud-test-runtime.json").read_bytes())
        added = actual.pop("restore_component")
        self.assertEqual(actual, json.loads(source_bytes("requirements/cloud-test-runtime.json")))
        self.assertEqual(added["postgres"]["version"], "15.8")
        self.assertEqual(added["python"]["version"], "3.13.16")
        for name in ("cloud-dev.lock", "cloud-build.lock", "cloud-locks.json"):
            self.assertEqual((ROOT/"requirements"/name).read_bytes(), source_bytes("requirements/"+name))

    def test_same_host_and_disabled_workflows_unchanged(self):
        for name in ("scripts/phase9_local_dump_restore.py", ".github/workflows/same-host-components-synthetic.yml",
                     ".github/workflows/same-host-recovery-synthetic.yml", ".devcontainer/Dockerfile", ".devcontainer/compose.yaml"):
            self.assertEqual((ROOT/name).read_bytes(), source_bytes(name))
        self.assertIn("false &&", (ROOT/".github/workflows/same-host-components-synthetic.yml").read_text())

    def test_reviewed_function_bodies_preserved(self):
        binding = json.loads((SUPPORT/"code-manifest.json").read_bytes())
        changed = binding["path_admission_changed_functions"]
        for name, functions in binding["original_function_definitions"].items():
            text = (SUPPORT/name).read_text()
            actual = {node.name: hashlib.sha256((ast.get_source_segment(text, node)+"\n").encode()).hexdigest()
                      for node in ast.parse(text).body if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
            for function, digest in functions.items():
                if function not in changed.get(name, []):
                    self.assertEqual(actual[function], digest, (name, function))
        self.assertEqual(set(changed["harness_controller.py"]), {"prepare_inputs", "apply"})

    def test_original_budgets_and_no_alternate_entry(self):
        value = json.loads((ROOT/"requirements/cloud-test-runtime.json").read_bytes())[profile.PROFILE]
        self.assertEqual(value["budgets"], {"work_seconds":1200,"cleanup_seconds":60,"generator_inner_seconds":120,
            "generator_cleanup_seconds":5,"generator_outer_seconds":125,"scratch_bytes":1073741824,"resource_floor_bytes":4294967296})
        self.assertFalse(value["same_host_entry_admitted"])
        self.assertFalse(value["full_restore_qualification"])
        self.assertFalse(value["preparation_image_is_worker_image"])

    def test_relocated_checkout_resolves_same_external_state(self):
        first = profile.resolve_paths(self.args, self.root/"checkout")
        other = self.root/"checkout-two"; other.mkdir(mode=0o700)
        self.assertEqual(first, profile.resolve_paths(self.args, other))
        self.assertFalse(self.args.state_root.exists())

    def test_state_in_any_code_or_context_rejected(self):
        for parent in (self.root/"checkout", self.root/"source", self.root/"backend"):
            with self.subTest(parent=parent.name):
                self.args.state_root = parent/"new-run"
                with self.assertRaises(ValueError): profile.resolve_paths(self.args, self.root/"checkout")
        self.args.state_root = self.root/"private"/"new-run"
        self.args.build_context = [self.root]
        with self.assertRaises(ValueError): profile.resolve_paths(self.args, self.root/"checkout")

    def test_existing_state_and_runtime_overlap_rejected(self):
        self.args.state_root.mkdir(mode=0o700)
        with self.assertRaises(ValueError): profile.resolve_paths(self.args, self.root/"checkout")
        self.args.state_root.rmdir()
        self.args.state_root = self.args.deps_root/"new-run"
        with self.assertRaises(ValueError): profile.resolve_paths(self.args, self.root/"checkout")

    def test_public_named_context_not_private_state(self):
        self.args.build_context = [self.args.deps_root]
        profile.resolve_paths(self.args, self.root/"checkout")
        self.args.state_root = self.args.deps_root/"new-run"
        with self.assertRaises(ValueError): profile.resolve_paths(self.args, self.root/"checkout")

    def test_symlink_relative_and_parent_traversal_rejected(self):
        link = self.root/"linked";link.symlink_to(self.root/"private", target_is_directory=True)
        for path in (link/"new-run", Path("relative"), self.root/"private"/".."/"new-run"):
            self.args.state_root = path
            with self.assertRaises(ValueError): profile.resolve_paths(self.args, self.root/"checkout")

    def test_private_parent_mode_and_owner_required(self):
        self.args.state_root.parent.chmod(0o750)
        with self.assertRaises(ValueError): profile.resolve_paths(self.args, self.root/"checkout")
        self.args.state_root.parent.chmod(0o700)
        with patch.object(profile.os, "geteuid", return_value=99999):
            with self.assertRaises(ValueError): profile.resolve_paths(self.args, self.root/"checkout")

    def test_resolution_does_not_create_or_start_anything(self):
        with patch.object(profile.subprocess, "run", side_effect=AssertionError("no subprocess")):
            profile.resolve_paths(self.args, self.root/"checkout")
        self.assertFalse(self.args.state_root.exists())

    def test_runtime_unknown_file_symlink_and_drift_rejected(self):
        values = vars(self.args); files = {}
        for prefix, (key, suffix) in profile.RUNTIME_ROOTS.items():
            directory = values[key]/suffix; directory.mkdir(parents=True, exist_ok=True)
            path = directory/"fixture"; path.write_bytes(b"synthetic")
            files[prefix+"/fixture"] = {"bytes":9,"sha256":hashlib.sha256(b"synthetic").hexdigest()}
        binding = {"runtime_files":files}
        self.assertEqual(profile.verify_runtime(values, binding), 4)
        extra = self.args.deps_root/"sitecustomize.py";extra.write_text("raise AssertionError")
        with self.assertRaises(ValueError): profile.verify_runtime(values, binding)
        extra.unlink(); extra.symlink_to(self.args.deps_root/"fixture")
        with self.assertRaises(ValueError): profile.verify_runtime(values, binding)
        extra.unlink(); (self.args.deps_root/"fixture").write_bytes(b"different")
        with self.assertRaises(ValueError): profile.verify_runtime(values, binding)

    def test_exact_entry_manifest(self):
        result = profile.verify_entry_bindings(ROOT, SUPPORT)
        self.assertEqual(len(result["execution_files"]), 7)
        self.assertEqual(len(result["runtime_files"]), 348)
        for name, digest in result["execution_files"].items():
            self.assertEqual(profile.file_sha(SUPPORT/name), digest)

    def test_binding_path_escape_rejected_before_read(self):
        for name in ("/etc/passwd", "../outside", "namespace/../../outside"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                profile.relative_name(name)

    def test_execution_requires_reviewed_clean_commit_tree(self):
        self.args.expected_commit = "a"*40; self.args.expected_tree = "b"*40
        def git(_repository, *args):
            return {("rev-parse","HEAD"):b"a"*40,("rev-parse","HEAD^{tree}"):b"b"*40,
                    ("status","--porcelain"):b""}[args]
        with patch.object(profile, "git", side_effect=git):
            profile.execution_binding(self.args, self.root/"checkout")
        self.args.expected_commit = None
        with self.assertRaises(ValueError): profile.execution_binding(self.args, self.root/"checkout")
        self.args.expected_commit = "a"*40
        with patch.object(profile, "git", return_value=b"dirty"):
            with self.assertRaises(ValueError): profile.execution_binding(self.args, self.root/"checkout")

    def test_docker_recipe_is_public_export_not_worker(self):
        text = (ROOT/".devcontainer/restore-component/Dockerfile").read_text()
        self.assertIn("public-runtime-export-only-not-worker", text)
        self.assertIn("RUN --network=none", text)
        self.assertNotIn("pip install", text)
        for n in ("component_musl", "component_gnu", "component_deps", "component_identity"):
            self.assertIn("--from="+n, text)
        for name in (".gitignore", ".dockerignore"):
            self.assertIn("**/*.dump", (ROOT/name).read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
