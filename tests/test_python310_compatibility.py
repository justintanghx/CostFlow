"""Focused local compatibility proofs, not a claim of running Python 3.10.

This standalone unittest also runs on a real 3.10 interpreter when available.
No daemon, shell, network, external service, or production target is invoked.
"""

import ast
import importlib
import json
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

UTC = timezone.utc  # noqa: UP017 -- this smoke test must itself run on Python 3.10.

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
MODULES = (
    "image_only_controller",
    "single_lock_release",
    "release_io",
    "artifact_identity",
    "backup_collector",
    "copy_extract",
    "rehearsal_entry",
    "production_deploy_gate",
)
sys.path.insert(0, str(SCRIPTS))


class Python310StyleDateTime(datetime):
    @classmethod
    def fromisoformat(cls, value):
        # The exact Python 3.10 API difference relevant to these external plans.
        if value.endswith("Z"):
            raise ValueError("3.10 does not accept the trailing-Z spelling")
        return super().fromisoformat(value)


def deadline_expression(module_name):
    tree = ast.parse((SCRIPTS / (module_name + ".py")).read_text(encoding="utf-8"))
    values = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "fromisoformat"
            and "transaction_deadline" in ast.unparse(node)
        ):
            values.append(node)
    if len(values) != 1:
        raise AssertionError("Expected one exact external deadline parsing expression")
    return compile(ast.Expression(values[0]), module_name, "eval")


class CompatibilityChecks(unittest.TestCase):
    def test_all_eight_modules_parse_as_python310_and_import(self):
        for name in MODULES:
            with self.subTest(module=name):
                source = (SCRIPTS / (name + ".py")).read_text(encoding="utf-8")
                ast.parse(source, feature_version=10)
                module = importlib.import_module(name)
                self.assertEqual(Path(module.__file__).resolve(), SCRIPTS / (name + ".py"))

    def test_four_aliases_are_the_identical_utc_singleton(self):
        for name in (
            "image_only_controller",
            "single_lock_release",
            "release_io",
            "production_deploy_gate",
        ):
            with self.subTest(module=name):
                module = importlib.import_module(name)
                self.assertIs(module.UTC, UTC)
                now = datetime(2026, 11, 10, 14, tzinfo=module.UTC)
                self.assertEqual(now.isoformat(), "2026-11-10T14:00:00+00:00")

    def test_imports_do_not_depend_on_a_datetime_utc_module_attribute(self):
        # A fresh process hides only the attribute absent in 3.10. This is an
        # import-dependency simulation, NOT execution of a different interpreter.
        code = """import datetime,importlib,json,sys,types
shim=types.ModuleType('datetime')
shim.__dict__.update({k:v for k,v in vars(datetime).items() if k != 'UTC'})
sys.modules['datetime']=shim
sys.path.insert(0,sys.argv[1])
for name in json.loads(sys.argv[2]): importlib.import_module(name)
print('all eight imports succeeded without datetime.UTC')
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, str(SCRIPTS), json.dumps(MODULES)],
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertIn(b"all eight imports succeeded", result.stdout)

    def test_z_and_explicit_offset_deadlines_preserve_the_same_instant(self):
        expected = datetime(2026, 11, 10, 14, 15, 16, 123456, tzinfo=UTC)
        for name in ("image_only_controller", "release_io"):
            expression = deadline_expression(name)
            for value in (
                "2026-11-10T14:15:16.123456Z",
                "2026-11-10T14:15:16.123456+00:00",
                "2026-11-10T22:15:16.123456+08:00",
            ):
                with self.subTest(module=name, value=value):
                    plan = {"transaction_deadline": value}
                    observed = eval(
                        expression,
                        {"datetime": Python310StyleDateTime},
                        {"plan": plan, "self": SimpleNamespace(plan=plan)},
                    )
                    self.assertEqual(observed, expected)

    def test_malformed_deadlines_remain_rejected(self):
        for name in ("image_only_controller", "release_io"):
            expression = deadline_expression(name)
            for value in ("not-a-dateZ", "2026-99-99T00:00:00Z"):
                with self.subTest(module=name, value=value), self.assertRaises(ValueError):
                    plan = {"transaction_deadline": value}
                    eval(
                        expression,
                        {"datetime": Python310StyleDateTime},
                        {"plan": plan, "self": SimpleNamespace(plan=plan)},
                    )


if __name__ == "__main__":
    unittest.main(verbosity=2)
