# Rebuildable cloud Install/Start definition

`scripts/cloud_environment_bootstrap.py render-settings` renders both settings
from one clean, explicitly fixed repository definition. The application source
is independent of that definition commit: the current reviewed candidate is
`95fda64de9e06ddd31be23edcf09319dee42740a`, tree
`b95947a2c40e6131159b4c882e0fb7982ac72009`.

The [candidate metadata](../cloud_environment_installation_settings.candidate.json)
and the two templates preserve Python 3.13.7, the existing lock hashes and optional
SDK isolation. Fresh task paths are `/workspace/CostFlow-Recovery-task-95fda64d`
and `/workspace/CostFlow-Recovery-venv-95fda64d`. The published e7 task, venv and
helper remain separate. No environment settings are published by these tools.

Run from the clean reviewed definition checkout, with output outside it:

```bash
definition_commit=$(git rev-parse HEAD)
definition_tree=$(git rev-parse 'HEAD^{tree}')
/workspace/.python/cpython-3.13.7-linux-x86_64-gnu/bin/python -I -B \
  scripts/cloud_environment_bootstrap.py render-settings \
  --commit 95fda64de9e06ddd31be23edcf09319dee42740a \
  --tree b95947a2c40e6131159b4c882e0fb7982ac72009 \
  --checkout /workspace/CostFlow-Recovery-task-95fda64d \
  --venv /workspace/CostFlow-Recovery-venv-95fda64d \
  --helper-source-commit "$definition_commit" \
  --helper-source-tree "$definition_tree"
```

The JSON contains exact `install_script` and `start_skill` text, both SHA-256
values, and the helper/source identities. Copy those two complete fields as a
pair only after review. Rendering reads local Git identity and templates; it
does not fetch, install, edit settings or publish an environment.

Install verifies the detached application commit/tree, obtains the exact helper
Git blob from the fixed definition commit, verifies its SHA-256 and stages it
under a content-specific new path. No Python constants are rewritten. The helper
then reuses the existing hash-locked setup only for a missing new venv; existing
wrong, dirty or partial state is preserved and rejected. Start verifies the same
helper and explicit source/paths before task edits. Credentials, network/privacy
permissions and owner settings remain outside these definitions.

For a later reviewed source, pass its full commit/tree and fresh task paths to
the same renderer. Do not modify helper code merely to replace a historical
source pin, reuse an old task path, or silently repair an old environment. Lock
or Python changes remain explicit reviewed changes to the definition.

A successful local fresh setup/preflight/doctor validates only that task's
source and dependencies. Environment SETUP/publication and a subsequent fresh
task's as-found preflight remain separately coordinated steps. Product, Windows,
restore, full cloud-chain and production acceptance are not established here.

For the reviewed `95fda64d` source, the [explicit new-task startup protocol](task-start-95fda64d-20261005/Start.md)
can be supplied in full by the coordinating parent in every new cloud task
prompt when Start injection is unobservable. It fetches the unchanged archived
Install from fixed definition `74ba3e16`, verifies its SHA-256, and executes it
only when all three dedicated paths are absent. Complete state is strictly
verified; partial, dirty, symlinked or mismatched state is refused. This profile
extends the task prompt, not the generic renderer or the historical archived
pair. Task-local initialization is not evidence that platform Install or Start
delivery was fixed, and does not republish the reusable environment.
