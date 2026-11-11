# Local observer materialization

This adapter was added from the reviewed, previously untracked operator file
SHA-256 `4f83ca5b515dc0876ef21e9c3f1f48b860f87c85c5f51d7d79d26035af22fbdc`.
It does not change signed application, controller or observer identities.

Copy approved probe sidecars to a local directory without modifying observer
JSON. Add `probe_materialization` to the coordinator-selected, hash-bound inputs:

```json
{
  "remote_root": "/exact/reviewed/input-root/observations",
  "local_root": "C:\\exact\\approved\\local\\evidence",
  "files": [
    {
      "remote": {"path": "/exact/reviewed/input-root/observations/probe.stdout", "bytes": 5, "sha256": "EXACT_SHA256"},
      "local": {"path": "C:\\exact\\approved\\local\\evidence\\probe.stdout", "bytes": 5, "sha256": "EXACT_SHA256"}
    }
  ]
}
```

Include every before/after (or after-canary) probe stdout/stderr descriptor.
The remote root must equal the reviewed plan observer script root plus `/observations`. The local root is explicitly selected by the coordinator. Mapping applies only to
these nested descriptors; signed-build, plan and other local inputs are never
remapped. Missing/duplicate/outside-root/reparse mappings fail closed. Original
observer JSON and its hash remain authoritative; mapping does not authenticate
the observer or prove that copied files originated remotely.

Invoke the adapter by absolute path using the actual Python interpreter. Set
`PYTHONPATH` **only in that child process environment** to the reviewed
`C:\Users\thuai\Documents\Codex\2026-11-05\task-4\release-operator2426`.
Do not persistently change the shell or system environment. Dependency hashes
are pinned in the adapter; repository operator versions are not substitutes.

Arguments:
`C:\Users\thuai\AppData\Local\Python\pythoncore-3.14-64\python.exe -B <absolute-repo>\scripts\release_2426_receipts.py deploy-smoke --inputs <absolute-inputs.json> --inputs-sha256 <hash> --output-dir <new-directory>`

For floor validation, replace `deploy-smoke` with `floor`. Outputs are exclusive
and never overwrite prior evidence. Existing approval/admission guards apply.

Local tests: use the same interpreter with `-B` and the absolute
`tests\test_release_2426_receipts.py -v`, setting `COSTFLOW_OPERATOR_ROOT` in the
test child environment to the reviewed operator directory. Tests use temporary
directories outside the repository. Reparse rejection is simulated without
requiring Windows symlink creation privileges. Python 3.14 runtime results are
not Python 3.10 runtime results.

## One-shot controller transport

`scripts/release_2426_supervise.py` supplies the existing controller input pipe.
It does not stage control files, grant approval, alter admission checks, run an
observer, or publish the client. Before invocation the independently accepted
plan, review, eight frozen controller modules and probes must have been placed
at the reviewed target input root and their exact hashes read back.

Use the actual local Python interpreter and explicit `--apply`, `--plan`,
`--plan-sha256`, `--review`, `--review-sha256`, `--recovery`, `--candidate`, and
`--output` arguments. The output directory must not exist. The default and
maximum timeout is 5,400 seconds and must fit the remaining approved deadline.
The same `costflow-prod` SSH identity invokes `sudo -n` and the exact reviewed
controller argv. Only the raw recovery archive followed by the raw candidate
archive and EOF enter stdin. No remote source archive copy is created outside
the controller's guarded staging operation.

On a successful actual SSH exit the supervisor preserves stdout, stderr,
source hashes, transport argv, exact controller argv and the execution record.
This is not deployment acceptance by itself. The original controller terminal
state plus actual before/after observations remain mandatory for the adapter.
Any nonzero exit, timeout, broken pipe, transport failure after process launch,
or verification drift requires readback. Killing the local SSH process does
not prove that the remote controller stopped, deployed or rolled back. Never
retry or roll back automatically. A failed local process launch is separately
recorded as `not_started`. No remote exit proof is reconstructed from state.

Before/after/after-canary observer JSON and its four probe sidecars are written
under `<reviewed-input-root>/observations` and copied without byte edits to the
local evidence directory. Do not create the controller's `receipt_directory`
before its own guarded operation. The mapping manifest binds each remote and
local sidecar separately. After-copy SHA-256 and byte counts are required;
matching names alone do not establish provenance.

Focused tests use only temporary fixtures/local Python subprocesses. They do
not constitute real SSH deployment, production admission or GUI acceptance.


## Root causes and result status

Both gaps were found before a production deployment was submitted. There is
no failed production deployment exit code to report for either gap.

1. The adapter consumed a `costflow.production_controller_execution.v1`
   record, but only test fixtures supplied one. No actual one-shot SSH process
   supervisor existed to feed the two archives and preserve the process
   result. `supervise()` and `run_process()` now supply that missing boundary.
2. `observation()` passed Linux absolute paths from the server's nested probe
   descriptors to `bound()`, which opened them as local Windows paths.
   `materialized_probe()` now validates an explicit root-limited remote/local
   byte mapping; it does not rewrite the original observation JSON.

`transport_status` distinguishes success (exit zero), failed (known nonzero
other than SSH 255), unknown (255, timeout, interruption, stream error), and
not_started (local process launch failure). The immutable `started.json`
event records a historically running local transport PID, not a live remote
controller assertion. Its `remote_status` remains unknown. A final execution
record supersedes that historical running event. A successful transport is
not itself a successful deployment; the controller terminal state and actual
service observations are required separately. A known failed transport still
requires remote readback before any next production action.

If interrupted or timed out, keep all files and use the original authorized
SSH connection to inspect the exact controller process, lock and receipt
state before deciding whether it is running, terminal, or unknown. Do not
rerun the apply command, remove the lock, or infer that killing local SSH
cancelled the server process. Missing or contradictory remote evidence leaves
the outcome unknown and blocks publication.
