# Source PostgreSQL with official native auth: passed Linux milestone

The separate `scripts/native_auth_source_postgres.py` backend integrates the
published lifecycle API from
[`2b9ede77`](https://github.com/justintanghx/CostFlow/commit/2b9ede77c76ed8c859c45eb28535525fcdf16c69).
Its provisioner and preserved historical qualification archive are unchanged.
[Run37054229004](https://github.com/justintanghx/CostFlow/actions/runs/37054229004)
passed on its sole attempt at clean implementation1df303c5, tree1f13d825, with
actual source-built PG15.8 and official native GoTrue/PostgREST artifacts. Exact
runtime receipts and run/activation identities are preserved in the
[dated archive](../qualification/archive/2026-10-02-native-source-auth/README.md).
Combined runtime196.56 seconds includes all real checks and complete cleanup;
job276 seconds, run281 seconds. Later receipt/documentation publication does not
claim execution at a new source commit. The old PG-only/native-Docker receipts
retain their own narrower runtime identities.
Final focused offline validation passed172 tests across the source adapter,
native extractor/integration, owner lifecycle and retained real-auth contracts;
maintained Ruff and diff checks passed. Independent read-only review found no
remaining material static blockers after the deadline and signal fixes. Those
offline checks did not acquire artifacts, build PG, start providers or activate
CI; the separately authorized clean runner subsequently performed the real run.

The prepared `/workspace/CostFlow-Recovery-task-e7a82530` checkout and existing
venv remain separate. No old Docker cache, extracted binaries, task state or
private receipt supplies a runtime input. The complete runtime inputs are GitHub
source, the existing dependency locks, and these official pinned artifacts:

| Input | Version/source | SHA256 of downloaded archive |
| --- | --- | --- |
| PostgreSQL | official v15.8 source distribution | `4403515f9a69eeb3efebc98f30b8c696122bfdf895e92b3b23f5b8e769edcb6a` |
| GoTrue | official supabase/auth v2.189.0 x86 release | `5d077774a7e0614d39d17e67b31dc4e39895af9b20fd42a282c97b8f4d4b1db4` |
| PostgREST | official v14.12 Linux static x86-64 release | `086e1ce85b597cd69d8e0ed0969abdecb4bc63572eaa63b162c6cfda993c0487` |

Exact official URLs, archive byte counts, provider binary hashes and source-tag
metadata remain in the existing extractor and owner provisioner. The new
acquirer uses ordinary authorized HTTPS, accepts only bounded redirects to
`release-assets.githubusercontent.com`, and validates each pinned archive
before parsing/extraction. Denied access fails; it does not change proxies,
credentials or routes. Signed redirect URLs and exception text never enter
receipts. No official artifact acquisition is attempted in the saved executor.

## Runtime and qualification boundary

The application uses canonical hash-locked Python 3.13.7. A separate stdlib-only
`/usr/bin/python3` supervisor uses the owner's `--serve` API and kernel pidfd
bindings. Registration blocks cancellation, and the owner's exec wrapper clears
the inherited signal mask before the supervisor starts. Identity binds nonce,
PID/create time and command; bounded newline JSON implements ready/verify/stop.
The PG owner alone builds, starts, verifies, stops and deletes its resources.

PostgreSQL builds under a fresh private prefix with pgcrypto, starts an owned
foreground process at an allocated IPv4 loopback port with16 connections, and
provides an empty `costflow_shadow`. The adapter verifies ownership, bootstraps
a synthetic admin SCRAM password via private socket SQL, verifies valid-password
TCP SQL identity and exact wrong-password rejection, and journals readiness
before initializing any shipping schema. Passwords never enter argv or receipts.

The narrow shared provider exercise preserves the cached-native Docker default
port5432 and all real assertions. Source mode supplies the allocated port,
including query-free GoTrue/pgx URI handling. It verifies actual GoTrue69auth
migrations, pgcrypto SHA256/builtin UUID, least-privilege role flags, five owned
native processes, six PostgREST/Admin/SQL component checks and all15 retained
shipping session protocol checks. No fake provider replaces the actual binaries.
The native malformed-token result remains403/bad_jwt; the container default
remains401. The synthetic loopback forwarder is not Kong. Exact-container,
full-stack, Supabase-image/production parity, release and Windows flags stay false.

## Time and cleanup contract

One standard ubuntu24.04 job has timeout30minutes and attempt1. Its first step
establishes a monotonic deadline26minutes ahead, including later checkout,
Python/locked setup and acquisition; locked setup additionally has an8-minute
step timeout. The adapter uses the earlier of that job deadline and its own
24-minute ceiling, so slow setup reduces runtime rather than consuming cleanup.
Four minutes remain for job overhead and text evidence validation/upload.

The adapter ends work240 seconds before its cleanup ceiling. The PG supervisor
ends work150 seconds before the same ceiling, leaving90 seconds for native
shutdown before PG's alarm can initiate cleanup. Retained native cleanup has a
declared worst case of five services times15 seconds. Providers/APIs stop first;
PG stops and proves foreground/group/detached-worker/listener absence next;
artifact files are deleted last. PG and artifact roots are siblings because the
PG owner inventories processes by executable or cwd under its own root.

Every cleanup owner is attempted even if another cleanup throws. Unproved native
absence preserves artifact files; unproved PG absence preserves PG files under
the owner's contract. Combined success requires all cleanup proofs. Literal
owned deletion manifests are frozen before deletion; no broad recursive cleanup
or global process kill is introduced. Timers restore elapsed deadlines, core
dumps are disabled during task work, and acquired binaries/build trees/credentials
are never uploaded. Dependency installation and the runner workspace are
ephemeral; no dependency/build/binary cache is retained.

Only `result.json`, `owned-resources.json` and `postgres.json` may be uploaded.
The validator bounds their combined raw size below2MiB with64KiB packaging
headroom, checks JSON/source/scope and successful-check completeness, and retains
them for one day. Failure receipts retain sanitized stages and cleanup outcomes;
they cannot become a pass. The component PG receipt continues to state that auth
integration and image/production parity are unqualified. The combined result
alone can qualify this bounded native source-PG protocol profile.

## Consumed activation — do not repeat

The published preparation `.github/workflows/native-source-auth.yml` retains a
literal false gate and no
schedule, dispatch, PR or matrix. It triggers only on creation of the previously
unused `cloud/native-source-auth-qualify-20261002` branch with a change to its own
YAML, all-zero before SHA, exact repository identity, and attempt1. The branch
now exists at activation84cb31c0 and its sole run passed. Development/receipt
publication does not match. Do not rerun this activation or the historical PG-only job.

The completed activation procedure was: after final offline review, publish the immutable implementation commit/tree
and an inactive preparation commit that pins checkout to that implementation.
The parent checked those pins, absence of the activation branch/prior run,
and a fresh account GitHubFree/$0 Actions Stop usage snapshot. Budget guards
require observation within one hour, at least60 included minutes and2MiB storage
headroom, and maximum incremental spending0. Historical billing values do not
fill those guards. The authorized writer then produced and read back the exact activation
commit/tree with only this YAML enabled and fresh budget fields populated,
before one direct branch creation through the existing connected GitHub app,
after unavailable Gittransport credentials blocked the unpublished local draft.
The final commit was not first referenced on a preparation branch. Do not
create/delete/recreate branches or republish identical commits to retry.

For a future separately authorized clean runner with frozen source and canonical
venv, the reusable entry is below. The consumed activation ref and its budget
snapshot are historical evidence, not fresh authorization:

```sh
python -B scripts/native_auth_source_postgres.py \
  --source-commit <frozen-implementation-commit> --source-tree <frozen-tree> \
  --pg-root /absolute/fresh-cf-pg --artifact-root /absolute/fresh-cf-artifacts \
  --output /absolute/fresh-cf-result --download-official --ci-budget-check \
  --absolute-deadline <job-monotonic-ceiling>
```

All three paths must be fresh, absolute, outside the checkout, with the same
existing parent. The PG socket path must fit the owner's length boundary.
No sudo/system install, public ports, global trust, private keys, production,
DockerHub, purchases, Windows edits or main/release changes belong to this job.
Offline checks do not establish the retained full product or release gate.
