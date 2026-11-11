"""Local-only adapter checks; requires reviewed operator via COSTFLOW_OPERATOR_ROOT."""
import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ADAPTER = Path(__file__).resolve().parents[1] / 'scripts/release_2426_receipts.py'


class MaterializationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.operator = Path(os.environ['COSTFLOW_OPERATOR_ROOT']).resolve()
        sys.path.insert(0, str(cls.operator))
        spec = importlib.util.spec_from_file_location('tested_receipts', ADAPTER)
        cls.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.adapter)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name).resolve()
        self.path = root / 'stdout'
        self.path.write_bytes(b'PASS\n')
        self.remote = {'path': '/var/tmp/release/observe/stdout', 'bytes': 5,
                       'sha256': hashlib.sha256(b'PASS\n').hexdigest()}
        local = dict(self.remote, path=str(self.path))
        self.mapping = {'remote_root': '/var/tmp/release/observe', 'local_root': str(root),
                        'files': [{'remote': self.remote, 'local': local}]}

    def test_linux_descriptor_materializes_without_rewriting_receipt(self):
        receipt = self.path.parent / 'observation.json'
        receipt.write_bytes(json.dumps({'probes': {'internal': {'stdout': self.remote}}}).encode())
        original = receipt.read_bytes()
        desc = self.adapter.descriptor(receipt)
        obj, _ = self.adapter.bound(desc)
        self.assertEqual(self.adapter.materialized_probe(obj['probes']['internal']['stdout'], self.mapping), b'PASS\n')
        self.assertEqual(receipt.read_bytes(), original)
        self.assertEqual(self.adapter.descriptor(receipt), desc)

    def test_invalid_maps_fail_closed(self):
        changes = [
            lambda m: m.update(files=[]),
            lambda m: m['files'].append(copy.deepcopy(m['files'][0])),
            lambda m: m['files'][0]['remote'].update(path='/var/tmp/release/observe/../stdout'),
            lambda m: m.update(remote_root='/different'),
            lambda m: m.update(local_root=str(self.path)),
            lambda m: m['files'][0]['local'].update(bytes=6),
            lambda m: m['files'][0]['local'].update(sha256='0' * 64),
            lambda m: m['files'][0]['local'].update(path=str(self.path.parent / 'absent')),
            lambda m: m['files'][0]['remote'].update(path='//var/tmp/release/observe/stdout'),
        ]
        for change in changes:
            with self.subTest(change=changes.index(change)):
                mapping = copy.deepcopy(self.mapping)
                change(mapping)
                with self.assertRaises((ValueError, FileNotFoundError)):
                    self.adapter.materialized_probe(self.remote, mapping)

    def test_content_drift(self):
        self.path.write_bytes(b'FAIL\n')
        with self.assertRaises(ValueError):
            self.adapter.materialized_probe(self.remote, self.mapping)

    def test_unapproved_root(self):
        with self.assertRaisesRegex(ValueError, 'Unapproved remote'):
            self.adapter.observation({}, phase='before_deploy',
                plan={'observer_code': {'path': '/approved/scripts/observer.py'}},
                plan_digest='', observer_digest='', now=None, materialization=self.mapping)

    def test_read_drift(self):
        from unittest.mock import patch
        with patch.object(Path, 'read_bytes', return_value=b'EVIL\n'):
            with self.assertRaisesRegex(ValueError, 'bytes drift'):
                self.adapter.materialized_probe(self.remote, self.mapping)

    def test_symlink_or_reparse_rejected(self):
        # Inject Windows reparse attributes, without requiring symlink privilege.
        from unittest.mock import patch
        original = Path.lstat
        target = self.path
        def lstat(path, *args, **kwargs):
            if path == target:
                from types import SimpleNamespace
                return SimpleNamespace(st_mode=0o100644, st_file_attributes=0x400)
            return original(path, *args, **kwargs)
        with patch.object(Path, 'lstat', lstat), self.assertRaises(ValueError):
            self.adapter.materialized_probe(self.remote, self.mapping)

    def test_actual_dependency_and_drift(self):
        env = dict(os.environ, PYTHONPATH=str(self.operator), PYTHONDONTWRITEBYTECODE='1')
        result = subprocess.run([sys.executable, '-B', str(ADAPTER), '--help'], env=env,
                                capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        root = self.path.parent / 'wrong'
        scripts = root / 'scripts'
        scripts.mkdir(parents=True)
        (scripts / '__init__.py').write_text('')
        for name in ('release_226_tail.py', 'release_226_feed.py'):
            (scripts / name).write_text('# incorrect dependency\n')
        env['PYTHONPATH'] = str(root)
        result = subprocess.run([sys.executable, '-B', str(ADAPTER), '--help'], env=env,
                                capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'Unreviewed release operator dependency', result.stderr)


if __name__ == '__main__':
    unittest.main()
