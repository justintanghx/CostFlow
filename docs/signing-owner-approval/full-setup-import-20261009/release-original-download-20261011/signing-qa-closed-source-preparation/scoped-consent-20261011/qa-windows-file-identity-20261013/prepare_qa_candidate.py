"""Update only specified QA run scalars; keep every other workflow byte unchanged."""
import ast
import base64
import hashlib
from pathlib import Path

import yaml

HERE = Path(__file__).parent
PACKET = HERE.parent
WORKFLOW = '.github/workflows/cloud-signing-prepared.yml'


def pin(raw):
    return len(raw), hashlib.sha256(raw).hexdigest()


def reconstruct_key(code):
    old = ('    def identity(value):\n'
           '        return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)\n')
    new = ("    def identity(value):\n"
           "        # Windows path ctime is creation time; handle ctime is metadata change time.\n"
           "        stamp = value.st_birthtime_ns if os.name == 'nt' else value.st_ctime_ns\n"
           "        return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, stamp)\n"
           "    def snapshot(value):\n"
           "        return identity(value) + (value.st_ctime_ns,)\n")
    assert code.count(old) == 1
    return code.replace(old, new).replace(
        'assert identity(os.fstat(stream.fileno())) == identity(opened)',
        'assert snapshot(os.fstat(stream.fileno())) == snapshot(opened)').replace(
        '        assert identity(ordinary(path)) == identity(opened)',
        '        after = ordinary(path)\n        assert snapshot(after) == snapshot(before)\n'
        '        assert identity(after) == identity(opened)')


def chunk(step, raw, index):
    body = raw[index*9000:(index+1)*9000]
    code = step['run']; lines = code.splitlines()
    node = next(n for n in ast.parse(code).body if isinstance(n, ast.Assign) and n.targets[0].id == 'raw')
    lines[node.lineno-1] = f'raw = base64.b64decode({base64.b64encode(body).decode()!r}, validate=True)'
    lines[node.lineno] = f'assert len(raw) == {len(body)} and hashlib.sha256(raw).hexdigest() == {pin(body)[1]!r}'
    return '\n'.join(lines)+'\n'


def update_call(code, variable, prefix, raw):
    body = [raw[n:n+9000] for n in range(0, len(raw), 9000)]
    parts = [(f'{prefix}.part-{i:02d}', *pin(b)) for i, b in enumerate(body, 1)]
    node = next(n for n in ast.parse(code).body if isinstance(n, ast.Assign) and n.targets[0].id == variable)
    lines = code.splitlines(); lines[node.lineno-1] = f'{variable} = reconstruct({parts!r}, {len(raw)}, {pin(raw)[1]!r})'
    return '\n'.join(lines)+'\n'


def build():
    original = (HERE/'original'/WORKFLOW).read_text()
    before = yaml.safe_load(original); after = yaml.safe_load(original)
    old_supplier = (HERE/'original/scripts/stage_derived_owner_inputs.py').read_bytes()
    supplier = (PACKET/'candidate/scripts/stage_derived_owner_inputs.py').read_bytes()
    delivery = (PACKET/'candidate/scripts/qa/exact-run/input_delivery.py').read_bytes()
    for step in after['jobs']['completed_package_qa']['steps']:
        name = step.get('name', ''); code = step.get('run', '')
        if name.startswith('Stage fixed costflow-public-tool-delivery.py part '):
            step['run'] = chunk(step, supplier, int(name.split('part ')[1].split('/')[0])-1)
        elif name.startswith('Stage fixed costflow-qa-input-delivery.py part '):
            step['run'] = chunk(step, delivery, int(name.split('part ')[1].split('/')[0])-1)
        elif 'def reconstruct(' in code:
            code = reconstruct_key(code)
            if name == 'Prepare identical public byte supplier outside the frozen controller':
                code = update_call(code, 'raw', 'costflow-public-tool-delivery.py', supplier)
                code = code.replace(str(len(old_supplier)), str(len(supplier))).replace(pin(old_supplier)[1], pin(supplier)[1])
            else:
                assert name.startswith('Select prior grant ')
                code = update_call(code, 'raw_input', 'costflow-qa-input-delivery.py', delivery)
            step['run'] = code
        elif str(len(old_supplier)) in code:
            step['run'] = code.replace(str(len(old_supplier)), str(len(supplier))).replace(pin(old_supplier)[1], pin(supplier)[1])
    # Only changed run scalar nodes are re-encoded; all workflow inputs/env/IDs/gates remain literal originals.
    tree = yaml.compose(original)
    def value(node, key):
        return next(v for k, v in node.value if k.value == key)
    nodes = value(value(value(tree, 'jobs'), 'completed_package_qa'), 'steps').value
    edits = []
    for old, new, node in zip(before['jobs']['completed_package_qa']['steps'], after['jobs']['completed_package_qa']['steps'], nodes):
        if old == new:
            continue
        assert {k:v for k,v in old.items() if k != 'run'} == {k:v for k,v in new.items() if k != 'run'}
        key, run = next((k, v) for k, v in node.value if k.value == 'run')
        dumped = yaml.safe_dump({'run':new['run']}, sort_keys=False, width=120-key.start_mark.column)
        scalar = yaml.compose(dumped).value[0][1]
        text = dumped[scalar.start_mark.index:scalar.end_mark.index]
        lines = text.splitlines(keepends=True)
        text = lines[0]+''.join(' '*key.start_mark.column+line for line in lines[1:])
        edits.append((run.start_mark.index, run.end_mark.index, text))
    result = original
    for start, end, text in sorted(edits, reverse=True):
        result = result[:start]+text+result[end:]
    assert yaml.safe_load(result) == after
    assert all(len(s.get('run', '')) <= 21000 for s in after['jobs']['completed_package_qa']['steps'])
    (PACKET/'candidate'/WORKFLOW).write_text(result)


if __name__ == '__main__':
    build()
