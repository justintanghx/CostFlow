# Current A/B and repaired C staged qualification — local preparation

This supersedes the counts and budget recommendations in
[CLOUD_REGRESSION_RESTORE_NEXT.md](CLOUD_REGRESSION_RESTORE_NEXT.md), not its
retained assertions, environment isolation or recovery requirements. Current deployment-fixture follow-up: [CLOUD_DEPLOY_CONTRACT_FOLLOWUP.md](CLOUD_DEPLOY_CONTRACT_FOLLOWUP.md).

No new
workflow, paid run, push, PR, main change, deployment or account setting is
authorized. The preserved focused45 receipt is run
[36840681496](https://github.com/justintanghx/CostFlow/actions/runs/36840681496):
45 passed, no skips/errors/failures, native Windows DPAPI, source
`09dc39e5123c5ee050d1aac38b2a29b9cddd1dea`, workflow
`c2ed68528498d944b0ec04c1b20ed26f04cb70d3`. It is focused evidence, not full C.

## Exact inventory and missing prerequisites

The base before this local preparation is clean commit
`c2ed68528498d944b0ec04c1b20ed26f04cb70d3`, tree
`ac0aed8e85a649c1e66e367cf2455f505a507acf`. Six selection contracts and two signed-identity regressions bring
current collection to **8,652 retained nodes**; discovery is 8,654 including the
two existing opt-in performance experiments. Existing 20 collect-ignore
historical modules remain disclosed exclusions. Collect both OS environments
again on the final committed source; drift blocks execution until reconciled.

| Exact partition | Nodes | Execution |
|---|---:|---|
| A Windows ready | 6,935 | Two xdist workers, loadfile, no restart |
| A real-input oracle | 3 | Windows, genuine SQLite fixture, two workers |
| A Nginx ingress | 9 | Linux Docker, real proxy, two workers |
| B Windows | 971 | 96 modules, fresh process per module, serial |
| C Windows | 720 | 81 modules, serial, native DPAPI and PG17.11 |
| C Linux recovery | 14 | One module, identity-bound PG15.8 Docker recovery |

A total is **6,947**, B **971**, C **734**. These six lists are disjoint and
cover exactly 8,652 retained nodes. Linux collection is not Windows validation.
A Windows-ready success still leaves **12 A nodes unexecuted**. Neither it nor
focused45 can be called a full gate. Full qualification requires all six
partitions at identical clean commit/tree and lock identities, zero nonzero
process exits, errors, failures, skips, missing or duplicated cases.

Three oracle node IDs:

- `tests/test_correctness_oracle.py::test_oracle_snapshot_nonempty_and_deterministic`
- `tests/test_correctness_oracle.py::test_oracle_detects_a_planted_difference`
- `tests/test_sync_replay_oracle.py::test_real_db_sync_replay`

**One genuine, consistent CostFlow SQLite database can serve all three.** The
first two require nonempty loaded source records, monetary cells, repeatable
snapshots and detection of a planted monetary difference. The third compares
full automatic splitting with six record subsets, preserving row/code/project
identity and four-decimal amounts. Its cached-versus-fresh view comparison is
report-only; do not claim cache parity from its exit status. The snapshot builder
can encode view exceptions as `!ERROR` markers; review those markers explicitly
rather than claiming rendering correctness merely from snapshot equality.

Use a closed/checkpointed consistent backup, or provide its required WAL state;
copying files from an actively written source is not a backup consistency proof.
A deidentified copy must derive from genuine data and retain relationships,
monetary/manual fields, masters and compatible schema. Never synthesize a
replacement or rename the repository nonproduction fixture as real data.
`load_headless(copy_first=True)` copies the database and existing WAL/SHM before
opening/migrating the copy; verify original fixture hash before/after.

Smallest outstanding user input: one authorized genuine database file (or an
accessible authorized artifact path), its provenance, and permission to use its
possibly sensitive contents in an isolated cloud runner. No password, production
write, or local THUAIXIN development is required. Put the fixture outside Git,
then copy it to ignored `data/costflow.db` before collection. Both oracle modules
otherwise search APPDATA; sync replay additionally searches LOCALAPPDATA. Do not
rewrite those environment roots. Fail preflight if an unexpected user database
would take precedence. Set `COSTFLOW_RUN_REAL_DB_ORACLE=1` and
`COSTFLOW_BUSINESS_API_READ_MODELS=0` only for this partition. Missing fixture
blocks the partition, never becomes a green skip. Hash/provenance and counts may
be retained; do not upload the database or business-valued stdout/JUnit without
review. Prefer approved sanitized input and sanitized evidence.

Search of tracked repository history, all task/original checkouts and accessible
workspace attachments/shared/library directories found no genuine fixture.
`tests/fixtures/phase9_nonproduction_authority/durable_source.sqlite` has only
adjustment/audit/conflict tables; its manifest labels the associated one-row
JSONL inputs nonproduction. Temporary pytest `data/costflow.db` files are generated
synthetic fixtures. This finding is limited to accessible authorized resources.

Nine `tests/test_source_ingress.py` nodes require
`COSTFLOW_TEST_NGINX_IMAGE`, Docker and a working host-gateway route to an isolated
HTTP receiver. Without the image they skip at runtime, invisible to collection
skip counts. Use Linux Docker; no Windows Linux-container capability is assumed.
Before execution, resolve and review an immutable official Nginx image digest,
record its version/image size, pull/inspect it and verify the snippet loads.
No existing pinned Nginx digest was found; this routine prerequisite remains
unverified, not a reason to request registry credentials or change account settings.
Keep 8 MiB exact-boundary, oversize rejection, chunked requests and other-route
1 MiB limits. Do not replace it with a Python mock or omit its nine nodes.

Other Linux collection skips are native Windows DPAPI, PowerShell, certificate
chain, file handles, cmd/robocopy and native mutex/browser lifecycle cases, routed
to Windows. Six contract-cache runtime capability guards were actually executed
here: all passed, none skipped. Windows still requires Bash with locked Python
on PATH, PowerShell 5 parsing, qcloud_cos/supabase imports and locked Playwright's
Chromium revision. These are preflight requirements, not verified by Linux.

## Accessible failure reconciliation

The current exact failure ledger is
`/workspace/costflow-ab-audit-20261001/accessible-failure-ledger.json`.
The untouched ed1f baseline deployment module had 62 failures/162 passes; repaired
09dc had 60 failures/164 passes on the same 224 nodes. No new failing nodes.
Two current-release guard tests improved. Remaining message categories: 31
ValueError, 21 AssertionError, five pytest Failed, two SystemExit, one RuntimeError.
Many are historical release expectations or release/rollback fences; categories
are not independent defect counts, and all 60 were subsequently repaired locally by scoped current-release fixture fixes:
226 deployment contracts now pass; see CLOUD_DEPLOY_CONTRACT_FOLLOWUP.md. Native
Windows and complete A/B qualification remain outstanding; the nodes remain in selection.

The four complete-C failures from run36829048418 were fixed and all four passed
in focused45. Full post-fix C remains unexecuted. Earlier documented 40k financial
pending-confirmation and 30k source-refresh cancellation failures both passed
on the ed1f complete-C run; that is evidence for that candidate, not current full
gate success. The historical direct-SQL architecture allowlist failure passes
its exact current contract locally. The historical cross-project ledger lock
failure has documented repair evidence, not a new current full-run receipt.
Historical 206 gate issues have no accessible complete raw node ledger: remaining
identities/root causes are **unknown**, not silently repaired. Historical full
pass documents describe different candidates and cannot qualify the current one.

## Bounded implementation selection

`scripts/cloud_test_selection_plan.json` maps exact source areas to exact nodes:

| Profile | Nodes | Scope |
|---|---:|---|
| split-money | 64 | Splitting, persistence/cache, synthetic and real replay |
| snapshot-transfer | 109 | Transfer, encoding, cancellation, grid export |
| cloud-authority-navigation | 45 | Preserved focused45 selection including four original failures |
| deployment-migration-guards | 230 | All deployment contracts plus seal migration; retains formerly failing contracts |
| qualification-tooling | 69 | Selection, partition, environment and feedback entry contracts |

This is reviewed focused feedback, never an automatic dependency-coverage claim.
Union all matching profiles and every changed test module; disclose overlaps.
Unknown paths or shared schema/RLS/auth/identity/revision/serialization/money
contracts, bootstrap/paths, locks/dependencies, markers/conftest/workflows escalate
to complete retained A/B/C. A profile above 450 nodes blocks bounded use; no
truncation. Recollect and review changed node inventory before use. The split
profile's real oracle remains an input blocker; never remove it without explicitly
reporting incomplete profile coverage.

The existing runner now accepts `--nodeids-file` only with one lane and
`--strict-coverage`. It collects the full lane, rejects empty/duplicate/stale or
whitespace selections, uses pytest argument files to avoid Windows argv limits,
preserves fresh B module processes and later-module execution after ordinary
failures, and records full universe, selected nodes and unexecuted gap. Strict
JUnit identity/cardinality and child outcomes remain enforced; a green report
cannot override a nonzero process exit. Reports explicitly distinguish
`reviewed_node_selection` and `full_lane`.

Use existing runner, one node per UTF-8 line, at a clean pinned final candidate:

```text
PY scripts/phase7s_pytest_lanes.py --lane a --workers 2 --strict-coverage --require-postgres --nodeids-file A_READY --evidence-dir OUT/a-ready
PY scripts/phase7s_pytest_lanes.py --lane a --workers 2 --strict-coverage --nodeids-file A_NGINX --evidence-dir OUT/a-nginx
PY scripts/phase7s_pytest_lanes.py --lane a --workers 2 --strict-coverage --nodeids-file A_ORACLE --evidence-dir OUT/a-oracle
PY scripts/phase7s_pytest_lanes.py --lane b --strict-coverage --require-postgres --evidence-dir OUT/b
PY scripts/ci_postgres_partition.py --platform windows --output OUT/c-windows
PY scripts/ci_postgres_partition.py --platform linux --output OUT/c-linux
PY scripts/ci_postgres_partition.py --verify C_WINDOWS/partition.json C_LINUX/partition.json
```

Nginx/oracle uses two workers under the existing A isolation contract. Fixture
sensitivity must be resolved before oracle evidence upload.
Before full accounting, compare the six selected manifests against the complete
retained collection; require exact disjoint union and same clean identity. Use
existing `complete_junit` on each selected manifest and preserve process exit;
do not count merged B and its shard reports twice. Aggregate even after test
failure; absent artifacts/timeouts are failed/incomplete. No aggregate workflow
was added or authorized in this preparation.

## Stages, realistic bounds and exact next approval scope

Evidence: complete C actually took Windows **61m41** (pytest58m31), Linux
**15m38** (pytest78s, image/setup dominated), aggregate21s. Focused45 took
Windows4m50, eight module processes121s; aggregate24s. Historical full runs were
109m27 and116m30 on different candidates/machines. No current hosted full A/B
per-lane timing exists. Do not subtract different-machine timings or extrapolate
per-node throughput. A15–60 and B20–90 minutes are low-confidence scheduling
allowances, not benchmarks; timeout always means incomplete failure. Oracle
runtime depends on the genuine fixture size and must be assessed before approval.

| Separately approved batch | Hard caps | Compute maximum | Artifact maximum / 7-day storage | Maximum total |
|---|---|---:|---:|---:|
| A-ready + Nginx + accounting | 60W + 15L + 5L min | $0.720 | 150 MiB / $0.009156 | $0.729156 |
| Real oracle + accounting, after input preflight | 15W + 5L min, provisional | $0.180 | 100 MiB / $0.006104 | $0.186104 |
| B + accounting | 90W + 5L min | $0.930 | 100 MiB / $0.006104 | $0.936104 |
| Full repaired C + accounting | 90W + 60L + 5L min | $1.290 | 150 MiB / $0.009156 | $1.299156 |
| All four staged batches | 255W + 95L min | $3.120 | 500 MiB / $0.030520 | **$3.150520** |

Rates checked earlier in this session on2026-10-01: Windows$0.010/min,
Linux$0.006/min, each job rounded upward; storage$0.25/GiB-month, seven days and
conservative28-day month. Sources: [runner pricing](https://docs.github.com/en/billing/reference/actions-runner-pricing)
and [storage](https://docs.github.com/en/billing/concepts/product-billing/github-actions#storage-pricing).
No included quota assumed. Current cumulative estimated compute/storage is
**$0.940009418**, not the actual bill. With the original$2 and conservative$0.50
buffer, remaining planning headroom is **$0.559990582**. All four staged maximums
would require a planning envelope of **$4.590529418** including prior estimate
and buffer. Even A-ready's60W+5L accounting cap alone is ~$0.636104, above current
headroom. Do not shrink timeout to create an illusory budget fit.

A meaningful optional sub-batch fitting that headroom is Nginx9 only +accounting:
15L+5L min,$0.120 compute +100MiB storage$0.006104, cumulative with prior and
buffer ~$1.566114. It would leave all Windows A/B/C and three real oracle nodes
unqualified. Resolve image pin first; this is a proposal, not execution authority.
The historical 2,000 included minutes/27 used snapshot is not current verified
billing/quota. Timing API zero is not proof of free usage. Timeouts are operational
bounds rather than billing hard caps; rounding/cancellation/tax uncertainty uses
the buffer. Verify current quota/billing before requesting any next run.

Recommended order: preserve focused45; classify/repair known A/B blockers with
focused checks; obtain authorized genuine fixture and immutable Nginx pin; commit
final local preparation; request an updated budget and one explicit staged batch
at a time. A/B then complete repaired C on the unchanged final candidate. Changes
between batches invalidate their combined full qualification. Do not replay old
focused checks as substitutes or launch paid A/B expecting a green result while
the full Windows gate remains unqualified.

Exact future approval must name immutable source commit/tree, workflow identity,
one attempt/no retry, chosen batch/node universe, Windows2025/Ubuntu24.04,
Python3.13.7 locked setup, PG versions/images where needed, fixture provenance and
privacy policy, timeout caps, gross cost/storage ceiling and allowed trigger.
If the trigger needs a dev-branch push, authorize that specific push separately;
never infer permission for PR/main/merge/release/deploy/settings/paid resources.
Existing focused bootstrap's before/attempt guard will not authorize another push.

## Safe local verification and qualification boundary

Evidence root: `/workspace/costflow-ab-audit-20261001`. Collection is not execution.
Local31 passed: selection/strict accounting contracts, two synthetic replay
contracts and current architecture allowlist. Separate9 passed: six contract
cache and three synthetic replay; real oracle explicitly deselected and disclosed.
Actual runner smokeA1 passed/B2 passed, each reports its full coverage gap and no
full-lane claim. Ruff passed on changed script/tests. Locked environment `pip
check`/doctor passed at the base candidate; Python3.13.7 and previous lock hashes
are unchanged. Fresh-clone locked reproducibility is retained in earlier setup
receipts, not inferred from an existing venv alone. No dependencies re-resolved.

Use the prior environment preflight in CLOUD_REGRESSION_RESTORE_NEXT unchanged:
exact hash locks/no cache, Qt/TLS native isolation, Bash and browser checks,
loopback disposable business/admin DSNs, PG17.11 on Windows, digest-bound PG15.8
plus Supabase recovery image on Linux, empty-public baseline preparation, image
space/inode checks, and always-stop only owned cluster/container identities.
Archive whitelisted identity, complete JUnit/manifests/summaries only; selected
uncompressed and zip sizes each <=49MiB, final <=50MiB/job, retention7days. No
truncation, DB dump, raw business stdout or binaries. Preserve failed nodes.

The retained14 recovery tests already exercise real dump/restore110 tables,
060→086 migration40k/438 projects, rollback/reapply and ownership/RLS/ACL drift.
They do not qualify production backups, formal application restore (excluded
historical tests), real JWT, private installed DPAPI, signed installation/update,
interactive Windows GUI or a4GB deployment. Formal restore still needs explicit
disposable target/backup manifest/source identity and application readback with
existing phase9 application-restore tooling; no production rehearsal is authorized.
Current gates remain **not release-ready**.
