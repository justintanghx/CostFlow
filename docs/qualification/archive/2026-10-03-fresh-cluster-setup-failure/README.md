# Failed hosted fresh-cluster setup attempt

Actual [run37081212239, attempt1](https://github.com/justintanghx/CostFlow/actions/runs/37081212239)
used activation `3b3723a186098e9efde6b795a91e7b4d4669e427`, tree
`fb607d2917283ebf8f23899f714c8cf441c92ab9`, first published directly to
`cloud/synthetic-fresh-cluster-qualify-20261002`. The job checked out frozen
runtime source `af25315d70a3bf655782788501a801903758f964`, tree
`da3249085380e9c5b83f1b3ded868bc18a6c956e`. Clean-source verification and manifest
hash matched the reviewed inputs.

The run remained **failed**:80 seconds overall,76 seconds for its one Ubuntu24.04
job. Budget, checkout and Python3.13.7 steps passed. Hash-locked dependency
installation and `pip check` succeeded, then the workflow invoked
`cloud_dev.py doctor --venv ...`. The real doctor parser accepts no such option,
so argparse exited2. The selected venv interpreter already chooses the environment.
Image acquisition, cgroup resource preflight, containers, fresh-cluster execution
and restore were never reached. This is an ordinary workflow invocation error,
not an observed memory/restore failure.

The always-run validator subsequently reported `receipt:missing`; upload was
skipped and the artifact collection was empty. No actual runtime receipt exists.
No runtime resource was created, and no positive runtime cleanup or qualification
claim is made. Hosted temporary-venv disposal remains the runner teardown policy;
no custom positive cleanup readback was recorded.

The [index](INDEX.json) binds the three preserved records by exact byte count and
SHA256: connector-derived terminal/source/job/timing/budget metadata, selected
exact safe CLI log lines, and the separately produced local repair JUnit. Full
raw job/provider logs, binaries, credentials and private URLs are excluded.
The parent reviewed fresh GitHubFree/$0 Stop usage at00:10:59Z and authorized
conservative1500-minute/2MiB allowances. The rounded storage display is not an
exact measurement. API zero billable milliseconds does not establish zero
included-minute consumption or settled account billing.

The ordinary repair removes only doctor's unsupported `--venv` argument; setup
retains its required `--venv`. It adds a regression that executes the actual
workflow doctor arguments against the real CLI, using the canonical locked venv.
The corrected doctor invocation succeeded locally, and **68 focused tests**
passed with no errors, failures or skips, plus Ruff. These are local source/CLI
checks, not a new hosted attempt. The qualified runtime, PG lifecycle, resource
guards and prior135 archive bindings remain unchanged. Source-file hashes and
the exact local JUnit are retained in the index.

The repair workflow is disabled with empty activation/budget pins. The consumed
activation ref is preserved unchanged and cannot be updated to satisfy its
first-created guard. Any future attempt needs a separately reviewed fresh
activation identity/ref, matching source/manifest/control pins, fresh account
headroom/$0 Stop usage and explicit retry authority. No automatic retry, guard
relaxation, main/release/production or paid resource action is included.
