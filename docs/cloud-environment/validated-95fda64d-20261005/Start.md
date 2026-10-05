Use the task-owned checkout /workspace/CostFlow-Recovery-task-95fda64d.

Expected application source:
Repository: https://github.com/justintanghx/CostFlow.git
Commit: 95fda64de9e06ddd31be23edcf09319dee42740a
Tree: b95947a2c40e6131159b4c882e0fb7982ac72009
Checkout mode: detached at the exact commit.
Branch cloud/cloud-chain-integration-20261002 is a discovery hint only; its latest HEAD must not replace the fixed commit.

Use Python 3.13.7 from /workspace/CostFlow-Recovery-venv-95fda64d/bin/python.
The application virtual environment is /workspace/CostFlow-Recovery-venv-95fda64d.

The standalone helper is delivered unchanged from repository definition commit
ce15e7364e4fd615b47489dc493a2904af02d3f9, tree 88ca2d9e34e58d925407146f7457c4a6c685a3ce.
Its path is /workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py and its SHA-256 is b824b9f5a67e688dff2fce663e396f250dddeb7c3c1ea67916583f10bc5b5b1d.
The helper source is a separate control definition; the application checkout remains at the application commit above.

Before any task edits, run this preflight in a shell:

```bash
set -euo pipefail
cd /workspace/CostFlow-Recovery-task-95fda64d
test -f /workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py
test ! -L /workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py
printf '%s\n' 'b824b9f5a67e688dff2fce663e396f250dddeb7c3c1ea67916583f10bc5b5b1d  /workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py' | sha256sum --check --status
/workspace/CostFlow-Recovery-venv-95fda64d/bin/python -I -B /workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py verify \
  --commit 95fda64de9e06ddd31be23edcf09319dee42740a --tree b95947a2c40e6131159b4c882e0fb7982ac72009 \
  --checkout /workspace/CostFlow-Recovery-task-95fda64d --venv /workspace/CostFlow-Recovery-venv-95fda64d
```

Require exit code 0 and status passed. Record the actual cwd, source commit/tree,
clean detached Git status, Python executable/version, dependency-lock checks and
pip-check result before beginning work.

Verification requires the actual cwd to equal the pinned checkout. It checks the
exact source commit/tree, clean detached checkout, dependency-input and lock
hashes, required source helpers, Python 3.13.7 and virtual-environment identity,
active locked package versions, passing pip check, and optional Tencent SDK isolation.

Use only the SHA-verified standalone helper above with all four explicit binding
arguments. Do not execute the historical scripts/cloud_environment_bootstrap.py
inside the pinned application checkout or rewrite its embedded pins.

Never fall back to /workspace/CostFlow, /workspace/CostFlow-Recovery-task,
/workspace/CostFlow-Recovery-task-e7a82530, /workspace/CostFlow-Recovery-venv,
a historical checkout, another interpreter or an unverified helper.

If the checkout, helper, Python environment or preflight is missing or fails,
stop dependent work. Report the failed stage and sanitized error without
credentials. Preserve existing and partial checkout/virtual-environment contents.
Do not delete, reset, overwrite, repair, reinstall dependencies, rerun installation,
change security settings or repin an old task to conceal the failure.

Keep Python provisioning and dependency locks unchanged. The optional Tencent
SDK remains outside the application virtual environment; installing a separate
SDK environment requires separate approval.

Preserve existing secrets, variables, network, privacy and owner settings, old
running tasks, checkouts and virtual environments. Start a fresh task after the
approved environment publication; do not migrate an old running task in place.

A passing preflight establishes source and dependency identity only. It does not
establish full cloud-chain, staging, Windows, restore, performance or production
acceptance, and grants no additional operational authority.
