"""Source integration only; no production admission or services are exercised."""
import ast
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import contract_transition_export as facade  # noqa: E402


def test_live_exercised_core_and_readback_ast_preserved():
    expected = json.loads((ROOT / 'integration/verified-core-ast.json').read_bytes())
    tree = ast.parse((ROOT / 'scripts/contract_transition_export.py').read_text(encoding='utf-8'))
    for name, digest in expected.items():
        node = next(n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name == name)
        assert hashlib.sha256(ast.dump(node, include_attributes=False).encode()).hexdigest() == digest


def test_packaged_bridge_and_query_import_without_external_path(tmp_path):
    from components.contract_reader.unpack import materialize

    reader = materialize(tmp_path / "original-reader")
    code = """import sys,json,hashlib
from pathlib import Path
root=Path(sys.argv[1]);sys.path[:0]=[str(root/'scripts'),str(root)]
import contract_transition_export as f
import contract_publication_queries as q
bridge=root/'scripts/native_export_bridge'
proof={'bridge_root':str(bridge),'bridge_modules':{name:hashlib.sha256((bridge/name).read_bytes()).hexdigest() for name in f.BRIDGE_FILES}}
m=f._load_bridge(proof)
assert q.verify_original_sources()==root
q.prepare_fixed_readers(bridge,proof['bridge_modules'])
assert m['export_packet'].source_hash(root)=='64a1651f97ff8d30f7c9e9f145a7d5f95d4f5fffea696973f0d7240cbb67ab34'
assert all(Path(x.__file__).resolve().parent==bridge for x in m.values())
try:f._require_registered_dependencies()
except f.ProductionExportNotReady:pass
else:raise AssertionError('production gate opened')
print('packaged_only_verified')
"""
    env = {k:v for k,v in os.environ.items() if k.lower() not in {'http_proxy','https_proxy','all_proxy','pythonpath'}}
    result = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(reader)], cwd=tmp_path,
        capture_output=True, text=True, timeout=90, env=env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'packaged_only_verified'


def test_external_bridge_root_is_rejected(tmp_path):
    with pytest.raises(ValueError, match='packaged directory'):
        facade._load_bridge({'bridge_root':str(tmp_path),'bridge_modules':{}})
    with pytest.raises(ValueError, match='packaged directory'):
        facade._packaged_bridge_root('scripts/native_export_bridge')


def test_replaced_packaged_module_is_rejected_without_import():
    bridge = ROOT / 'scripts/native_export_bridge'
    proof = {'bridge_root':str(bridge),'bridge_modules':{name:'0'*64 for name in facade.BRIDGE_FILES}}
    with pytest.raises(ValueError, match='Reviewed protocol module changed'):
        facade._load_bridge(proof)


def test_original_component_rejects_changed_extracted_script(tmp_path):
    from components.contract_reader.unpack import materialize, verify

    root = materialize(tmp_path / "reader")
    script = root / "scripts/contract_publication_queries.py"
    script.write_bytes(script.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="file changed"):
        verify(root)
