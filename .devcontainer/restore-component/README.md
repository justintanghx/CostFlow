# Explicit synthetic component profile

The default PG16.15/Python3.13.7 environment is unchanged. The additive
`restore_component` profile uses the exact official PG15.8/Python3.13.16 images,
the original `cloud-dev.lock` component closure, and the reviewed seven modules.
It does not qualify the original same-host entry or production restore.

One repository entry (plan only unless `--execute` is supplied):

```sh
python -B scripts/cloud_dev.py restore-component \
  --source-root /external/frozen-generator-12282 \
  --backend-root /external/frozen-backend-bdc6 \
  --runtime-root /external/public-runtime \
  --deps-root /external/component-dependencies \
  --identity-root /external/worker-identity \
  --state-root /external/private-owner0700/new-unused-run
```

These are path examples, not executable evidence or approval. Source HEAD/tree
must be exact 12282; bdc6 and prerequisite362cb objects must be present. The
backend file is compared with the actual bdc6 Git object. Never overwrite the
generator's different original runner. Execution additionally requires the
reviewed clean **new integration commit/tree**, with `--expected-commit` and
`--expected-tree`; no placeholder creates an executable plan. All runtime
snapshots must match every public byte in `code-manifest.json`.

State must be absent under an existing owned0700 parent, outside the integration
checkout, frozen code, runtime snapshots and every `--build-context`. Every
ancestor is checked for symlinks. Source/target data, credentials, dump, staging
and logs are created only there. Code uses read-only binds; no host ports or
external container network. Work1200s + cleanup60s, generator120+5s, outer125s,
UID1000 workers, UID70 PG, fences and exact owned cleanup are retained.

The optional Dockerfile is a **public export recipe**, not a replacement worker
or a claimed new verified image. It has four named BuildKit contexts:
`component_musl`, `component_gnu`, `component_deps`, `component_identity`, each
being only the matching public namespace of the reviewed snapshot. Never pass
the whole cache/state directory. It checks all348 files, the real official
pg_dump, GNU bytes from the Python base, and the complete original identity-file
prefix. It does not install packages or fetch unpinned versions. Any future
build/pull needs the task's normal network authorization and a separate actual
build/clean-environment receipt; no such operation is performed by plan.

The original source URL/RECORD provenance is retained. Full compressed wheel
rehashing is still incomplete; the tested closure is not the full application
environment. The public historical pure-tool receipts under `runtime-provenance`
are original immutable evidence, not fresh environment/capacity assertions.

Original `same-host-components-synthetic.yml` stays disabled. Its15min job and
13min execution step do not cover the preserved21min maximum. The formal
same-host root directory/instance, lock/attempt, resource/coverage, native tool
layout, decode and application/migration gates remain independent and untested
by this profile. No original same-host admission is relaxed.
