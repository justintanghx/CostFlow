# Optional PUBLIC runtime export only. This is not the harness worker image.
# The harness still uses the exact official Python and PostgreSQL identities.
# Named contexts must contain only their hash-bound public namespace, never
# a checkout, the complete runtime cache, private state, dump or credentials.
FROM postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809 AS official_pg
FROM python@sha256:70729b46c69b4f1e97c4822c1af3df53a1476cf5ddc6c087c0c10bc3a5678c2f AS public_runtime_export
ENV PYTHONDONTWRITEBYTECODE=1
COPY --from=official_pg /usr/local/bin/pg_dump /verification/official-pg_dump
COPY --from=component_musl / /opt/costflow-component/runtime/official-musl-runtime/
COPY --from=component_gnu / /opt/costflow-component/runtime/official-gnu-runtime/
COPY --from=component_deps / /opt/costflow-component/dependencies/
COPY --from=component_identity /passwd /opt/costflow-component/identity/passwd
COPY --from=component_identity /group /opt/costflow-component/identity/group
COPY scripts/restore_component_profile.py /verification/restore_component_profile.py
COPY tests/restore_component_harness/code-manifest.json /verification/code-manifest.json
RUN --network=none python -B - <<'PY'
from pathlib import Path
import json, os, sys
sys.path.insert(0, '/verification')
from restore_component_profile import verify_runtime
root = Path('/opt/costflow-component')
binding = json.loads(Path('/verification/code-manifest.json').read_bytes())
assert verify_runtime({'runtime_root': root/'runtime', 'deps_root': root/'dependencies',
                       'identity_root': root/'identity'}, binding) == 348
assert Path('/verification/official-pg_dump').read_bytes() == (root/'runtime/official-musl-runtime/usr/local/bin/pg_dump').read_bytes()
for name in binding['runtime_files']:
    if name.startswith('official-gnu-runtime/'):
        relative = name.split('/', 1)[1]
        assert Path('/'+relative).read_bytes() == (root/'runtime/official-gnu-runtime'/relative).read_bytes()
for name in ('passwd', 'group'):
    base = Path('/etc/'+name).read_bytes()
    candidate = (root/'identity'/name).read_bytes()
    assert candidate.startswith(base)
    expected = (b'costflow_synthetic:!:1000:1000:Synthetic component worker:/nonexistent:/bin/false\n'
                if name == 'passwd' else b'costflow_synthetic:!:1000:\n')
    assert candidate[len(base):] == expected
# Only new public image paths: never chmod a cache, host path or private state.
for path in (root, *root.rglob('*')):
    assert not path.is_symlink()
    os.chmod(path, 0o755 if path.is_dir() or 'official-' in str(path) else 0o444)
PY
LABEL org.costflow.usage="public-runtime-export-only-not-worker-or-same-host-qualification"
USER 1000:1000
CMD ["/bin/false"]
