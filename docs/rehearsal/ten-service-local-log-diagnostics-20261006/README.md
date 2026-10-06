# Bounded local logging repair and synthetic failure diagnostics

Run [37389646787](https://github.com/justintanghx/CostFlow/actions/runs/37389646787)
failed at `db_start`. Artifact `11381050661` was read back with ZIP SHA-256
`eb88c846e2ab80d8384cbc213e0c0240b9869365110bcd9b3b4acbb6559e7e82`.
Its original Docker error body and `State.Error` were not retained. It records
257 captured/classified bytes, CLI exit 1, container exit 128, no OOM, and two
generic classifications. Final owned recovery completed, removing 53 new
images and preserving 6 baseline images. VM teardown was not observed.

The real create-service argument generator reproduced those results locally
with cached Ubuntu, `/bin/true`, the actual UID/resource/security/log options,
18 generated read-only PG configuration binds and four tmpfs mounts. Its causal
error was `failed to initialize logging driver: compression cannot be enabled
when max file count is 1`. Adding only `--log-opt compress=false` made the same
model start and exit 0. Both owned container/network/file sets were removed.
[Docker documents compression enabled by default](https://docs.docker.com/engine/logging/drivers/local/),
and [Moby 28.4.0 rejects compression with a single log file](https://github.com/moby/moby/blob/v28.4.0/daemon/logger/local/config.go).
This proves a deterministic configuration defect and strongly supports the
cloud diagnosis; it does not recover or prove the lost cloud error verbatim.

## Implementation

All ten services now create with `local`, `max-size=16k`, `max-file=1`, and
`compress=false`. Running-container validation, snapshots and owned failure
diagnostics require and retain the same setting. No log-file count or disk
budget was increased.

The original failed return is classified immediately and retains at most 1024
ASCII characters of error structure after redaction. A merged stdout/stderr
capture is counted once. Known synthetic passwords, signing secrets, JWTs,
tokens, per-service secret/key/DSN environment values, owner ID and private
directory are registered before service creation. URI/libpq DSNs, bearer tokens,
full or partial JWTs, opaque tokens, escaped credentials and Unix/Windows/UNC
paths are also redacted before character truncation. Truncated known-secret
suffixes are removed before serialization.

`State.Error`, controlled status and PID are collected only after exact owned
image and both owner labels have passed. Existing container log collection
continues to export fixed classifications. Arbitrary environment, argv, raw
stderr, exception text and log bodies remain excluded. The same sanitizer
rechecks the typed structure at each reduction, including private receipt,
outer receipt, repeated reduction and always-recovery. Specific logging cause
codes and explicitly reported errno numbers remain available.

## Evidence and limitations

- S: `3c5eabcd2f43142bb39902736fa2c4638153fc8f`
- T: `6ff3058cc55ee5db905f9952eed08119a75b7d3f`
- K: published HEAD of `prep/cloud-ten-local-log-diagnostics-20261006`; this
  commit cannot embed its own identity. Its only additional code change is the
  `SDK_UNUSED_SOURCE` tuple binding to S/T.
- The final source selection ran 232 cases: 231 passed, one retained TCP relay
  case failed `relay:process_identity`. That unchanged case passed in the first
  setup run and in the single focused recheck. The exact transient cause was
  not isolated. Both final suite and recheck JUnit are retained; this is not
  represented as an uninterrupted clean suite pass.
- The first 229-case run used `/tmp`, which is a different device from `/` on
  this executor. Six orchestration/transport cases stopped at the existing
  same-filesystem precondition. The final selection restores the established
  `--basetemp` under `/workspace`. No shipping precondition was weakened.
- Construction binding plus all 33 new regressions: 50 passed, no failures,
  errors or skips. Ruff passed. The owner/relay class is unchanged. Image pins,
  shipping argv, memory/CPU/disk limits, helper programs, PG configuration
  generator, migration safeguards, workflow and canonical inventory tool are
  unchanged.
- One bounded real cached-image pair: old configuration exit 128, repaired
  configuration exit 0, complete owned cleanup; maximum one container, 512 MiB,
  0.5 CPU, 45 seconds, no pulls or published ports. The controller redactor was
  subsequently hardened for partial JWTs and escaped libpq passwords; final
  offline regressions cover that change. The real control was not repeated.
- The exact Supabase and deadline-helper source images were not locally cached.
  The model substituted Ubuntu and `/bin/true`, omitted deadline-helper binds,
  and did not start PG. It does not qualify executable modes/UID resolution in
  the exact image, PG startup, migrations, the ten-service running window or
  production recovery.
- No Actions started, production/server/data access, permission changes, image
  download, paid resources, integration/main mutation or full product gate.
  Python 3.13.7, the saved clean e7a82530 checkout and five active worktrees remain.

The exact new tuple requires independent review. Any future full cloud run also
requires current owner budget evidence and explicit owner execution through the
existing workflow. Earlier budget packets describe their historical tuple and
snapshot; this seal does not renew them or authorize dispatch.

Inspect `candidate-bindings.json`, `validation.json`, `review-handoff.json`, the
unaltered failed-run summary, both source/recheck JUnit files and the native
control record. Local scratch evidence expires after seven days; published
rehearsal evidence follows the repository lifecycle policy.
