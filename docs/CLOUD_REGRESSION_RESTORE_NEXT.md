# Next retained regression and recovery qualification — local preparation

Current A/B audit and post-fix staged budget: [CLOUD_AB_STAGED_QUALIFICATION.md](CLOUD_AB_STAGED_QUALIFICATION.md). Earlier counts/budget below are historical planning evidence.

Prepared 2026-10-01 against development commit
`5d7f100b0ddc8632d7b65a65cd9472d51eb861f5`, tree
`aca0b7b2bdeb5d8d38ad3c2d77d44643d34edf2e`.
Read-only remote check confirmed main remains
`1178b2ccca247d526ae3dd564d209f341b588ab3`.
This plan supersedes P1 scheduling advice in CLOUD_QUALIFICATION_NEXT.md,
not its historical evidence. No fourth CI, push, PR, deployment, production
access or paid resource was authorized or performed. Cloud only; no THUAIXIN.

## Decision and complete accounting

Recommend **complete C first**, then separately budget A/B. Do not shorten
timeouts to label the entire gate affordable. Even the old 120/90/5-minute
full-job caps exceed the remaining budget. This batch can qualify C only.

Fresh Linux collection, before these new orchestration contracts:

| Retained partition | Nodes | Modules | Execution |
|---|---:|---:|---|
| A | 6,919 | 523 | Windows, 2 xdist workers, loadfile, no restart |
| B | 969 | 96 | Windows, serial fresh process per module |
| C Windows | 720 | 81 | Serial PG17.11, desktop/API/financial |
| C Linux | 14 | 1 | Serial identity-bound Docker PG15.8 recovery |
| Total retained | 8,622 | — | Disjoint A/B/C node sets |
| Separately authorized experiments | 2 | 2 | Excluded by existing retained contract |

The added 20 orchestration contract cases increase A to **6,939** and total
retained to **8,642** (all discovery including experiments: 8,644). B/C unchanged.
Exact node inventory is in `/workspace/qualification-evidence/inventory.json`;
C node lists are `c-linux/partition.json` and `c-windows/partition.json` there.
Those C receipts say `executed=false`; collection is not a test pass.
Recollect at the final pinned commit on each OS; investigate any count/node
change before spending on tests. Linux collection is not proof of Windows discovery.

Keep all 20 pre-existing `tests/conftest.py:collect_ignore` historical modules
out of the *retained* universe, and disclose that boundary. In particular,
application-restore orchestration tests are not in retained A/B/C. This is not
every historical test in Git. The two performance nodes are
`test_preseed_flow_startup_postgres.py::test_fresh_process_preseed_startup[086_production_occ]`
and `test_v2_performance_baseline_postgres.py::test_unified_flow_edit_source_authoritative_baseline[086_production_occ]`.
They are not silently allocated to C; the C partition script now uses the same
`gate_c and not performance_experiment` expression as the lane runner.

## Local orchestration changes

Reuse `phase7s_pytest_lanes.py --strict-coverage`: collect the entire lane first,
record exact node IDs, require exact JUnit case cardinality and identity, and
reject failures/errors/skips including child outcomes even if suite counters
claim zero. Existing default local lane behavior is preserved. B remains
module-isolated and runs later modules after ordinary test failures.
Lane summaries now carry commit/tree/dirty state. Reject `PYTEST_ADDOPTS` in
strict lanes and C partitions. C reuses the exact JUnit verifier. Before execution
it enforces clean source, Python/lock checks, disposable DB routing and exact
PG version; aggregate verification rejects dirty, missing or inconsistent
Python/PG/lock identities. No product/assertion/lock changes.

The initial preparation left the workflow unchanged. The local follow-up now
prepares the guarded C-only bootstrap described in the final section below;
it has not been pushed or triggered.

## Jobs, bounds and runtime evidence

| Proposed next job | OS / work | Planning duration, not measured promise | Hard job cap |
|---|---|---|---:|
| C Windows | windows-2025, all 720 C nodes except recovery module | 20–75 min, low confidence | 90 min |
| C recovery | ubuntu-24.04, all 14 recovery nodes | 10–45 min including large image pull, low confidence | 60 min |
| C accounting | ubuntu-24.04, download capped reports and verify | 1–3 min | 5 min |

Evidence supporting caution: run36822848577 Windows 19 selected cases took
236.15 s pytest / 395 s job; Linux 33 took 73.56 / 160 s. These are subsets,
not a linear per-node throughput model. The documented 23309766 full gate
took **116 min 30 s** on 2026-09-26, with 6,717 A passes, 965 B passes and
656 C passes plus failures/skip, on a different machine/candidate. No current
per-lane full-run timings or successful recovery timing are available here.
The ranges above are scheduling allowances inferred from that evidence and
scope, not benchmarks or guarantees. Timeouts remain failed/incomplete,
never truncated passes. No automatic retry or worker restart.

For a later full attempt budget Windows **180 min** for static+A+B+C,
Linux **90 min** recovery and aggregation **5 min**. The historical near-two-hour
run and current larger suite make 120 min a risky full Windows cap on a
standard hosted runner. Alternatively fund a separate A/B Windows job up to
120 min after the C batch. Evidence may only be combined at the identical
clean commit/tree and locks; any product/test change invalidates that combination.

Pricing checked 2026-10-01: standard x64 Windows $0.010/min, Linux $0.006/min,
each job rounded up to whole minutes. Storage conservatively $0.25/GiB-month,
7 days / 28-day month, no free allowance assumed. References:
https://docs.github.com/en/billing/reference/actions-runner-pricing and
https://docs.github.com/en/billing/concepts/product-billing/github-actions .

| Scenario | Compute maximum | Storage maximum | Prior estimate + $0.50 buffer | Planned cumulative |
|---|---:|---:|---:|---:|
| Recommended C: 90W + 60L + 5L | $1.290 | $0.009156 (150 MiB) | $0.662002 | **$1.961158** |
| Old full caps: 120W + 90L + 5L | $1.770 | $0.009156 | $0.662002 | **$2.441158** |
| Conservative full: 180W + 90L + 5L | $2.370 | $0.009156 | $0.662002 | **$3.041158** |

Only ~$0.0388 of planning headroom remains after the recommended maximum.
Compute spend is an estimate ($0.162 for the prior three batches), not the bill;
the timing API's zero was not evidence of free usage. The $0.50 is a reserve,
not tax paid. Recheck actual usage/rates and rounding before approval/execution.
Job timeouts are operational bounds, not an account billing hard cap; cancellation
and setup timing uncertainty use the reserve. If the revised bound exceeds $2,
propose Linux recovery alone (60 min; cumulative ~$1.0251 with one 50 MiB artifact),
then seek a new budget for the rest. Do not automatically spend on another batch.

## Exact environment and execution contract

All jobs: same clean immutable prepared commit, Python **3.13.7**, raw-byte
`cloud-locks.json` checks, both build/dev hash locks, no dependency cache.
Run existing `cloud_dev.py setup --venv <new RUNNER_TEMP path>` and use that
venv's Python throughout; setup invokes `pip check`. It installs fixed build
backends, requires wheels except crcmod1.7, and disables build isolation for
that source package. Do not regenerate locks or accept CRLF drift. Record
ImageOS/ImageVersion, CPU/RAM, Python/packages, lock hashes, actual PG version,
commit/tree, workflow commit and attempt. Runner/apt images remain rolling.
Reuse the pinned checkout/setup/upload action SHAs already in the bootstrap;
fetch full history/tags for touched-source Ruff, `persist-credentials: false`.
Pin and review download-artifact's full SHA when preparing the aggregate job.

Environment: `QT_QPA_PLATFORM=offscreen`, `PYTHONUTF8=1`,
`PYTHONFAULTHANDLER=1`, `PIP_NO_CACHE_DIR=1`. Empty PYTEST_ADDOPTS, no external
pytest plugins/filters/maxfail, no opt-in performance flags. The only databases
are new job-owned instances, never tunnels, shared services or production DSNs.
Run `cloud_dev.check_test_database()` before preparation. Use explicit matching
loopback port 55439, database `costflow_shadow`, runtime `costflow_business`
(NOSUPERUSER/NOBYPASSRLS) and admin `postgres`; prohibit alternate libpq routing.
Reuse `.devcontainer/init-test-db.sql`, then `prepare_ci_postgres.py` once on
empty public. Keep its refusal to overwrite existing public data.

Windows: check PGBIN initdb/pg_ctl/psql/createdb executables and **17.11** before
creating a fresh RUNNER_TEMP cluster with trust limited to loopback, UTF8 and
locale C. Reuse the completed financial workflow's creation/always-stop steps.
Validate server_version_num=170011 (the existing finance-windows database
preflight is reused by the C runner). For later A/B jobs, put the venv on PATH,
verify native PowerShell plus
`COSTFLOW_TEST_BASH=C:\Program Files\Git\bin\bash.exe`, and verify Bash can run
`python3 -c "import json"`. Import qcloud_cos and supabase. Install Chromium
using the locked Playwright package (`python -m playwright install chromium`);
record actual browser revision. The C-only fixture/module audit found no
Playwright/Chromium/Bash/PowerShell test invocation, so the prepared C-only
workflow omits the browser download and A/B-specific shell probe. No personal
browser profile/Excel login.

Linux: install existing EGL/GL/glib/xkbcommon-x11/xcb-cursor libraries; Docker
daemon with loopback publishing, exec, restart, inspect and ID-bound removal.
Use the already verified service image
`postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809`
and require server_version_num=150008. Separately pull the recovery image
`supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b`.
The plain service image cannot replace it: recovery asserts PG15.8, logical WAL,
pg_cron/pg_net workers and extension behavior. Record daemon storage driver,
free bytes/inodes and pulled image size before tests. A failed pull blocks the
job; never broad-prune a runner or substitute a tag to get green. Local Docker
pull failed at layer registration with ENOSPC despite workspace df showing
21 GiB free; workspace capacity does not establish daemon backing-store capacity.
No complete image/container was left in Docker's inventory; partial layers may
remain in the managed daemon. No cleanup outside owned objects was attempted.
The subsequent read-only registry-manifest probe hit Docker Hub's unauthenticated
pull rate limit. Do not change registry credentials or bypass that limit; CI must
prove its own pull prerequisite, and image expansion/peak disk usage is unmeasured.

After setup/preparation, commands (PY is the locked venv executable, OUT a new
repository-external directory):

```text
PY scripts/ci_postgres_partition.py --platform windows --output OUT/c-windows
PY scripts/ci_postgres_partition.py --platform linux --output OUT/c-linux
PY scripts/ci_postgres_partition.py --verify DOWNLOADED/c-windows/partition.json DOWNLOADED/c-linux/partition.json
```

For funded full/A-B jobs retain all these additional commands, preserving exit
status of each and running subsequent lanes after test failures, not setup failure:

```text
PY -m compileall -q business_api costflow scripts tests CostFlow.py
PY -m ruff check tests
PY scripts/check_touched_ruff.py --base v2.4.6 --head HEAD --output OUT/touched-source-ruff.json
PY scripts/gen_docs.py --check
PY scripts/phase7s_pytest_lanes.py --lane a --workers 2 --require-postgres --strict-coverage --evidence-dir OUT/a
PY scripts/phase7s_pytest_lanes.py --lane b --require-postgres --strict-coverage --evidence-dir OUT/b
```

Aggregation runs on `always() && !cancelled()` after both test jobs, even if one
fails. Require both expected artifacts; verify hashes from their archive identity,
same clean source commit/tree, same lock identities, exit codes, full C universe
734, Windows720/Linux14, disjoint union and zero skip/error/failure. C's verifier
already enforces the core partition check. For A/B also require strict summaries,
their exact JUnit/node matches, A6939/B969 and mutually disjoint node sets whose
union with C equals all retained collection. Missing artifacts or timeouts fail.
Do not set continue-on-error on final gate/aggregate. Preserve all failed node IDs
and exception categories; a shared fixture failure is not many independent defects.

Reuse bootstrap's report-archive step with explicit whitelist: JUnit, collected
node JSON, lane summaries, C partition.json, doctor/run identity, touched-Ruff
JSON. Include B shard JUnit plus merged report, but count only merged once.
No DB dumps, source datasets, raw PostgreSQL/stdout logs, binaries or secrets.
Per job total selected uncompressed bytes AND zip <=49 MiB; final uploaded
artifact <=50 MiB, compression-level0, retention7 days, no cache. Three artifacts
<=150 MiB. Fail if too large; do not truncate evidence to make the gate pass.
Report sizes/expiration after the run. Always stop only the exact job cluster;
recovery fixture validates container ID/image/labels before removal. Cancellation
may preclude fixture cleanup; hosted runner disposal is the final containment.

## Restore/migration scope and outstanding inputs

The 14 recovery cases preserve metadata, data, ACL/ownership and pre-056 schema;
prove atomic failure on second rename, reject changed identities/destinations,
unexpected sessions, replication state and complex ACL chains; perform real
pg_dump/pg_restore of manual decisions and command guards; and exercise nonempty
060→086 upgrade with 40,000 sources/438 projects, injected rollback/reapply,
ledger hash and RLS/permission/index/trigger tamper refusal. Keep these scales.
Dump/restore stays in the fixture-owned container and no dump is uploaded.

`phase9_migration_rollback_reapply.py` is also retained with contract tests, but
standalone `--apply` requires a separately named disposable DB (it explicitly
refuses costflow_shadow/staging/protected defaults), DSN env, expected database,
commit/tree/source-archive SHA256 and appropriate seeded contents.
`phase9_application_restore_gate.py --apply` further requires expected-manifest,
business-scenario, business-gate and business/migration/combined output paths.
`phase9_restore_business_verify.py` verifies the frozen business facts and
roles/permissions. None of those formal input packages has been supplied for
this candidate; do not manufacture them from current output or claim the
14-node module replaces application restore qualification.
`phase9_ops_backup_restore_monitoring.py` uses SSH/server env and may install
monitoring or run remote drills: outside this task and the recommended CI scope.

Provider backup coverage, cluster roles beyond pg_dump, non-DB files, external
decryption controls, real restored application readback, installed-client
upgrade/downgrade and mixed-writer manual flags remain separate obligations.
No new backup platform, production connection, signed build or paid VM.

## Failure ledger and limits

Keep the 206 historical gate issue records unresolved as a ledger until exact
nodes/categories are available; raw ledger/JUnit is absent from this fresh clone.
Do not invent a 206-defect list or silently mark it fixed. Current handoff records
five Linux DPAPI-blocked financial tests subsequently passing on real hosted
Windows; this resolves that subset only. The earlier CRLF setup failure and its
successful correction remain historical evidence.

Documented older failures include ledger lock/input-coverage timeouts
(CLOUD_PERFORMANCE_232.md), and the 23309766 40k ambiguous recipient plus 30k
source-cancel 15-second timeout (COSTFLOW_DATA_PATH_REPAIR_V2_STATUS.md). Later
historical repairs/releases do not prove this candidate; all retained tests stay.
The headers_disconnect lock-stack compatibility fix is already in the branch;
do not relax its exact exception/backpressure assertions.

Clean hosted A also has explicit gaps:
`test_correctness_oracle.py`'s two real-SQLite cases lack the required database;
`test_sync_replay_oracle.py::test_real_db_sync_replay` needs opt-in plus that real
input. Do not fetch personal/production data or create a synthetic replacement
and call it the same qualification. Strict A will remain non-green if skipped.
Windows-native skips in Linux collection are another reason not to run A/B here
as Windows qualification. Interactive GUI, COM, install/upgrade, real sources,
4GB whole-system behavior and production equivalence remain unqualified.

## Local evidence and exact future approval scope

Fresh authenticated clone in `/workspace/CostFlow-qualification`, separate from
untouched `/workspace/CostFlow`. No `.agents/skills` or SKILL.md exists in either
checkout or the exposed workspace skill directory; AGENTS.md and cloud docs read.
Python installed under `/workspace/qualification-python`; isolated venv
`/workspace/qualification-venv`; no global Python/environment rewrite.
Locked setup/pip check, collection, static compile/docs, maintained tests Ruff,
22-file committed touched-source Ruff and local changed-file Ruff passed.
Focused orchestration: 56 passed/1 real-Windows DPAPI skip; restore helper
contracts: 33 passed. These are local tool checks, not A/B/C qualification.
Evidence root `/workspace/qualification-evidence`; setup/pull logs are
`/workspace/qualification-setup.log` and `/workspace/qualification-image-pull.log`.
Ordinary evidence expires after 7 days; no deletion is authorized by this plan.

Future approval would cover exactly: publish the reviewed local preparation
commit plus one guarded bootstrap entry to the existing development branch;
one run, attempt1, three jobs 90/60/5 minutes, capped artifacts above, no retries.
Before that approval, review the prepared concrete bootstrap diff and its pinned
commit, verify current remote-before and absent duplicate runs, confirm monitor
access and budget. If the remote has moved, stop and reconcile without force.
Do not touch main, open a PR, trigger existing main/PR CI, change auth/settings,
deploy, release or provision resources. The existing manual workflow may not be
dispatchable from a nondefault branch; use the already established guarded
bootstrap only after explicit authorization. This local plan does not grant it.

Final result remains **NOT RELEASE READY** even if the recommended C batch passes.

## Pre-approval clarification: C inputs versus release evidence

**None of the 720 Windows or 14 Linux C nodes requires the missing real-SQLite
oracle input or formal application-restore evidence package. No additional user
data is needed for this C batch.** A second collection with both synthetic
loopback DSN bindings present produced 734 unique C nodes, zero skip/skipif/xfail
markers, and repository fixture definitions from only conftest.py,
test_business_api_postgres_roundtrip.py, test_phase9_shadow_postgres_gate.py and
test_phase9_database_recovery_postgres.py. Evidence:
`/workspace/qualification-evidence/c-prerequisites.json` and
`c-prerequisites-collection.log`. This collection never connected to a database.

The first two DB fixture modules skip when runtime DSNs are absent, which the
new partition execution preflight now rejects before any pytest process. They
seed isolated schemas or probe the prepared synthetic public baseline; no real
business dump is read. Recovery's 14 cases construct their own identities,
data, roles and dump inside the verified container. Repository fixtures already
exercise the intended synthetic contract; no replacement fixture is required.
They legitimately prove shipping SQL/API behavior on synthetic data, including
restore/readback and 060→086 rollback/reapply. They do not prove a production
backup's completeness, private-user decryption, external backup policy or
formal application/installed-client restore. Those are later release evidence
gaps, not execution blockers for these 734 nodes.

The three missing real-SQLite oracle cases are A-only; clean hosted runners will
skip those without explicitly supplied legitimate inputs. Creating synthetic
stand-ins would change their real-input qualification claim and is not proposed.
The formal application-restore wrapper is excluded by the existing historical
collect_ignore contract and is not invoked by these 14 recovery nodes. Its
missing manifests/scenario/gate block a future invocation of that wrapper only.
There is no identified missing-input forced skip/failure within C once setup is
correct; actual product assertions, resource/time limits and runtime compatibility
can still fail. Zero collection skip markers does not prove zero runtime skips.

Windows version evidence: completed run36822848577 reported native PG17.11.
The official Windows2025 image inventory checked 2026-10-01 also lists PG17.11
and image version 20260922.270.2:
https://github.com/actions/runner-images/blob/main/images/windows/Windows2025-Readme.md .
That is not inspection of a future allocated VM. Require both postgres.exe
17.11 and connected server_version_num=170011; fail before tests on drift.
The 720 C tests do not assert PG15 specifically; running them on native PG17.11
matches the retained Windows lane but does not give those 720 tests PG15 proof.
The plain Linux PG15.8 service and Supabase PG15.8 recovery image are distinct
fixed digests listed above. The actual recovery fixture separately asserts
150008 inside its owned container, logical WAL and both extension workers.

Local ENOSPC belongs to this environment's managed Docker layer registration;
local registry rate limit belongs to its unauthenticated registry request path.
Neither proves the same failure will occur on a clean hosted runner, nor proves
that hosted storage or pull quota is sufficient. Keep an ordinary bounded pull
as a paid-job setup prerequisite and stop on failure. No retries, mirror/tag
substitution, quota bypass, new credential or broad cleanup is authorized.
Complete expanded image size and peak restore disk usage remain unmeasured.

Readiness: **the C test scope needs approval, not additional user fixture input**.
The original six-file local preparation plus the follow-up workflow edit are
reviewable. A concrete C-only bootstrap is now prepared locally (not pushed):
`.github/workflows/cloud-foundation-first-run.yml`, fixed test commit
`ed1f2c3c5195e054f063146082daeec83758964e`, tree
`7183f7bbf24a9343f953186a36ffe060934b2f95`. The event remains a push to the exact
existing development branch with the exact workflow path filter; each job
requires before=`5d7f100b0ddc8632d7b65a65cd9472d51eb861f5` and attempt1.
The 90/60/5 minute caps, setup/status propagation, bounded artifact packaging,
download and aggregate checks are implemented. The Linux image pull has a
15-minute step cap within its 60-minute job. It uses download-artifact v6 SHA
`018cc2cf5baa6db3ef3c5f8a56943fffe632ef53`, resolved read-only from its official tag.
No remote publication is authorized by creating this local diff.

The aggregate checks exact archive members (no extraction paths), sizes, hashes,
run/attempt/workflow/source identity, actual JUnit nodes and child outcomes,
Windows720/Linux14 and the 734-node union; it then invokes the existing partition
verifier for source/environment/partition consistency. It uses Python3.13.7 and
stdlib only. All jobs preserve failed status; aggregate runs after failed test
jobs and rejects absent reports. The report whitelist is C JUnit/partition plus
run identity, with aggregate summary as the third artifact. No raw DB log/dump.

Local workflow validation parsed YAML, compiled all embedded Python, checked
branch/path/before/attempt/ref/action SHA/cap/retention settings, and exercised
archive-to-aggregate plumbing in a clean detached worktree at the pinned source.
Four **synthetic plumbing** cases behaved correctly: complete reports accepted;
modified report hash, hidden skipped testcase despite zero suite counters, and
missing artifact rejected. These generated JUnit reports are explicitly fake
harness data, never evidence that 734 product tests ran. Evidence is
`/workspace/qualification-evidence/workflow-simulation/checks.json`.
The archive simulation substitutes Windows platform metadata on Linux; it does
not test Windows filesystem or PowerShell semantics.

Actual Windows full-C execution, native PowerShell job setup, Docker recovery,
GitHub job-condition evaluation, remote artifact transport and complete combined
timing remain untested. Treat the 20–75/10–45 minute ranges as low-confidence
allowances; 90/60 are maximum cutoffs, not predicted runtimes or completion
promises. Before execution, recheck remote-before/no duplicate runs, readable
monitoring, rates/usage and approve exactly one push/run with no retries. If the
branch moved, reconcile and review a new guard rather than force-pushing.
