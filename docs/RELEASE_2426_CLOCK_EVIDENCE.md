# Release 2.4.26 process evidence and clock domains

This is an operations-only result/evidence transport correction. It does not
change the signed 36f application, eight frozen d17983 controller modules,
af03 observer, product acceptance scope, or release order. Coordinator-selected
genuine evidence is required. Hashes bind bytes, not who produced them.

## One attempt, two clocks

`release_2426_supervise.py` launches the original `costflow-prod` SSH identity
once. Its `started_at` and `finished_at` remain genuine **local** process times.
The exact controller argv recorded in `execution.argv` is unchanged. The outer
SSH command calls the new self-contained `release_2426_envelope.py` first.
Recovery TAR, candidate TAR, and EOF pass to the controller through inherited
stdin. The wrapper also inherits stdout and stderr without interpreting them.

The server wrapper accepts only `controller` and the frozen `observer` role.
It builds the child argv itself; there is no arbitrary command option. It
verifies its expected SHA, frozen code, plan/source/target bindings, and, for
controller execution, the accepted review and remaining **server** deadline.
No local timestamp is compared with a server deadline.

The wrapper exclusively creates `ROOT/process-envelopes/UNIQUE/` and writes
`reserved.json`, `started.json`, and `final.json`. It never creates the
controller's top-level `plan.receipt_directory`. Existing output paths are
refused, not overwritten. Only `started.json` and `final.json` are acceptance
inputs; partial files block acceptance.

Started/final records bind role, phase, root, daemon, plan/review hashes, source,
operational commit, exact argv, helper SHA, output directory, timeout, child
PID, and Linux boot identity. Their clocks contain `utc`,
`monotonic_before_ns`, and `monotonic_after_ns`. UTC is sampled between the two
monotonic readings. The final record additionally binds the raw started-file
hash, finish clock, child exit, outcome, and readback requirement.

UTC elapsed time must fit the measured monotonic bracket. The only precision
allowance is 1 microsecond, the datetime serialization quantum. This is not a
host clock offset or a permitted skew. Reversed/inconsistent clocks and changed
boot identity fail closed. No OS clock correction or inferred offset is used.

## Outcomes and interruption

Exit zero with complete valid evidence is completed. A genuine nonzero child
exit is failed, never not-started. Interrupted wait or timeout is unknown and
requires readback. The wrapper does not kill, terminate, retry, roll back, or
resubmit the controller. The local supervisor can terminate its local SSH
process; this does not prove the remote controller stopped.

A started record proves only that a process started historically. Missing or
partial final evidence is unknown, not proof of current running or not-started.
Before any further consequential action, the coordinator must read the actual
server state. A running claim additionally requires current PID, command, boot,
and process-start identity checks so a reused PID cannot pass. No automatic
retry/monitor is introduced. Failed or unknown evidence cannot produce deploy,
smoke, or floor acceptance.

## Current server readback

The existing read-only fetch uses exactly the original SSH prefix followed by
`sudo -n python3 -I -B -`. Preserve the raw script and run it through the actual
local `run_process`. Augment that actual result with:

- `schema: costflow.server_evidence_readback_execution.v1`
- `scope: production`, `producer: actual_process_supervisor`, `synthetic: false`
- `transport_argv`, local `script` descriptor, and `script_sha256`.

The inherited result retains local start/end, exit, outcome, transport status,
timeout/errors, bytes written, and raw stdout/stderr descriptors. Its stdout
is the actual server JSON, not a rewritten or inferred receipt:

- `schema: costflow.server_evidence_readback.v1`
- `target_root`, `daemon_id`, `plan_sha256`, `review_sha256`, `boot_id`
- `captured_clock` sampled after collecting bytes; `captured_at` equals its UTC
- `files`: unique keys mapping to `{path, bytes, sha256, base64}`.

Fetch the actual envelope started/final files, state, observation JSON, and all
four observation probe sidecars. Each original file is materialized unchanged.
The adapter verifies the downloaded raw bytes against the server fetch and
keeps the existing strict Linux-to-local probe mapping. The local fetch interval
must have completed recently. Server freshness is measured against the genuine
server `captured_at`, not local wall time. Envelope-to-fetch monotonic agreement
also checks that the same server clock remained consistent.

## Adapter inputs

In addition to the previous signed plan/review/source/state/probe inputs:

- `envelope_code`: descriptor of the reviewed local helper bytes.
- `server_envelopes`: keys `controller`, `before_deploy`, `after_deploy`, and,
  for floor, `after_canary`; each value has local `started` and `final` descriptors.
- `observer_executions`: phase keys with genuine local observer process records.
- `current_readback`: the actual augmented local fetch result descriptor.

Observer execution schema is `costflow.observer_execution.v1`, with production
scope, actual-process producer, synthetic false, exact child `argv`, exact
`transport_argv`, `server_envelope_output`, `envelope_sha256`, and unchanged
`run_process` result fields. Outer argv flags may be ordered differently, but
must exactly match the envelope, including the helper hash and timeout.

Server terminal state and observations must fall within their respective
server process envelopes. Before/controller/after ordering is checked in both
server evidence and actual local transport intervals without mixing clocks.

Floor additionally requires `canary_execution`, schema
`costflow.local_canary_execution.v1`, actual-process producer, synthetic false,
unchanged successful local result fields, and the exact `canary` descriptor.
Its real interval covers official canary invocation through CLI completion and
receipt verification, not only Windows Sandbox launcher exit. Local causality
must be after-deploy observer end <= canary start <= verified_at <= canary end
<= after-canary observer start <= observer end <= current readback start.
Official canary/feed validators and service-identity checks still apply.

## Read-only validation without deployment

A minimal genuine observer plan may omit review/admission. Use role `observer`
and omit `--review-sha256`; the wrapper records null. Keep the frozen observer
and its probe inputs unchanged. A read-only run cannot substitute for controller
execution and cannot pass `prepare_receipts`.

The local adapter exposes `readback_context`, `server_envelope`, and
`observation` for this check. Supply `review_digest=None`, the actual reviewed
helper digest, and current server clock. Verify observation start/end within
the returned server interval and bind its raw file to `argv[-1]` using
`readback_file`. Use new unique output paths; never alter prior evidence.

The receipt adapter must be imported by absolute path with child-only
`PYTHONPATH` pointing to the reviewed `release-operator2426` directory. Its
legacy tail/feed hashes remain pinned. Python 3.10 syntax checks are not proof
of a Python 3.10 runtime run; focused local tests use the available Python 3.14.
