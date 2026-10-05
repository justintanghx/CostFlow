# Bounded projection fixture follow-up, 2026-10-05

The missing empty-FLOW prerequisite from the [earlier eight-service startup](../synthetic-staging-startup-20261005/README.md)
is now closed in a separate **ordinary PostgreSQL15.8 / native Python3.13.7**
lane. Four automatically queued bootstrap jobs and five source-import jobs
succeeded through the shipping worker. Two synthetic amounts,32.78 and17.22,
produced two project-recognized FLOW leaves and a project dynamic-cost summary
of **50.00**. Independent SQL and the retained provider agreed on content and
persisted revision/job/batch bindings. This does not qualify the previously
built Business container image or the ten-service production target.

The clean execution source was `4040ace825124b3f59433b5f805e5c0e455a6ad2`,
tree `f42a8ea13d70abedd4194472d6f6bd8576b95f37`, on
`prep/cloud-projection-fixture-20261005`. That source changes documentation only
relative to the earlier startup's product source. The saved e7a82530 checkpoint
and Python3.13.7 environment were preserved. This delivery adds an ordinary
fixture and evidence, without product code, Dockerfile, workflow or runner changes.

## Reused path and observed terminal

1. `phase9_synthetic_migration_rehearsal.seed_database` populated a fresh owned
   empty DB from tracked synthetic declarations and the existing migration
   engine. All74 ledger entries013–086 were present. This lane uses the original
   text-session fixture; the prior UUID container fixture remains separate.
2. The unchanged `phase9_synthetic_api_rehearsal.initialize_owned_empty_flow`
   required exact loopback binding, DB/version/owner, nonprivileged runtime role,
   expected public schema inventory and zero source/input/job/output counts.
   It called shipping `rebuild_flow_projection` and read back empty revision1.
   No output/status INSERT or manual bootstrap enqueue was used.
3. `business_api.compute_projection_jobs.main --loop --max-jobs 5` automatically
   queued vendor, supplier, project and contract bootstrap jobs. All four had
   succeeded status, nonzero persisted output revision, finished_at and no error.
   The provider read complete `cost_summary:1`, with project-1 at0.
4. The ordinary [source fixture](source-fixture.json) entered through
   `PostgresBusinessRepository.import_source` and ImpactGraph. All five returned
   import-job IDs succeeded in the running worker. Independent SQL read two
   source rows, two FLOW leaves recognized as project-1, the import batch-bound
   FLOW output and job-bound project snapshot. The provider then read complete
   `cost_summary:2`, with dynamic cost50.00.
5. The protected74-row ledger, role attributes and relation owner/ACL/RLS hash
   matched before/after:
   `18876a86251442bea7a2dc36d1d4a6e27ec746c63b6c48863e5f187aac3a0900`.
   This is functional fixture evidence, not a restored production oracle.

[projection.evidence.json](projection.evidence.json) preserves all nine terminal
jobs, SQL financial outputs, initializer checks, source hashes, resource samples
and private evidence hashes. Earlier failures remain in their original record.

Focused verification passed the retained guard module: **40 passed**, no
failures/errors/skips. Money, identities, protected state, source/raw hashes,
local links and unchanged prior evidence were checked. The inert reference
validator remains valid with `ready=false execution_supported=false`. Product
source is unchanged, so no full gate or full service-stack rerun was performed.

## Eight service identities and denied Admin build

These are the eight real names from the earlier serial startup. Full config IDs
and repository digests are in both evidence files. Four vendor versions matched
the owner's declared tags; equality to deployed production IDs/configuration
remains unverified.

| Canonical name | Actual image config ID prefix | Declared identity comparison |
| --- | --- | --- |
| auth | `369913f15697` | GoTruev2.189.0 matches declared version; digest385184459f57. |
| rest | `f4cf0696ca63` | PostgRESTv14.12 matches declared version; digest54000f24847d. |
| kong | `d2ccf3dc8b78` | Kong3.9.1 matches declared version; digest6addf50e6bd8. |
| supavisor | `992c366444f2` | Supavisor2.9.5 matches declared version; digest31c2f05b13b1. |
| business_api | `af44963e9658` | Real source build; no RepoDigest/production parity. |
| projection_job_executor | `af44963e9658` | Same Business image; prior fixture failed project rollup. |
| diagnostics_retention | `af44963e9658` | Same Business image; prior bounded retention passed. |
| ai_gateway | `c4d4f2b3fb88` | Real source build; no RepoDigest/production parity. |

Support DB was ordinary PG15.8, config ID`f5d14bcd5e0c`, repository digest
`2c0d947901cf`. **It was not supabase/postgres:15.8.1.085.** The exact Supabase
image failed layer registration for disk space and was not retried. The earlier
vfs forecast omitted expanded layer/container copies; production disk admission
must account for actual expanded sizes, current/rollback images and reserves.

Admin's fixed index was host`pypi.tuna.tsinghua.edu.cn`; the planned package path
category was`/simple/fastapi/`, for`fastapi==0.115.6`. Observed403 was the existing
proxy's **HTTPS CONNECT** rejection before an origin response. It was neither an
established origin HTTP403 nor a tool approval policy rejection. No source
replacement or retry after denial occurred.

## Resources, deadlines and positive cleanup

This follow-up pulled/built zero images and made no external/provider requests.
Cached immutable PG alone used768MiB RAM/equal swap cap,1CPU,256PIDs, read-only
root, UID:GID999:999, cap-drop ALL, no-new-privileges,512MiB PGDATA tmpfs and
two16MiB tmpfs mounts. The retained helper supplied creation, identity, limits,
loopback/readiness and cleanup checks. A private controller adapted invocation;
no repository runner or framework was added.

An initial local attempt used an internal bridge. Docker left its requested
host port unallocated; the unchanged guard refused before schema seed or worker
execution. The container was stopped/automatically removed, and a cleanup helper
assertion raced automatic removal. Exact die/destroy events, name/ID absence,
owned network removal and original inventory equality subsequently closed
cleanup. This failed attempt is retained. The accepted attempt used a separate
bridge with IP masquerade disabled and only127.0.0.1 published. Scope was
synthetic PG protocol only; this does not attest every host networking policy.

GNU timeout stayed parent of the PG entrypoint, with180s deadline/5s KILL grace;
controller alarm was210s. Native worker had150s alarm,60CPU-second limit, one CPU
affinity,256file descriptors, pool2/concurrency1 and768MiB process-tree RSS guard.
Actual PG lifetime was4.615seconds; graceful stop and worker both exited0 with
positive absence. Workload deadline expiry was not exercised. The earlier
BusyBox wrapper execed its payload as PID1, where default TERM was ignored.
Its corrected shell retains PID1 and supervises a child; the separate143/137
TERM/KILL probes passed. Earlier service lifetimes remain unqualified.

PGDATA measured53,779,843bytes. Root free never fell below21,071,904,768bytes;
observed clone/disk growth was about847MiB, within2GiB allowance and above8GiB
reserve. Sampled worker RSS peaked122,769,408bytes; whole16GiB cgroup usage
peaked5,955,047,424bytes. These do not prove Lighthouse4GB capacity.

Exact labeled-ID readback preceded stop. Auto-remove die/destroy events and
positive absence proved PG/tmpfs removal. The owned empty bridge was removed.
Final inventory equals the original: **zero containers, zero volumes, original
five images and bridge/host/none networks only**. No prune, daemon filesystem
deletion or production action occurred. Private outputs remain0700/0600 with
seven-day expiry2026-10-12.

Supabase PG acquisition, Admin startup, full-stack/current-image parity,
production data/backup oracle, existing secure destination selection and
real-target deploy/rollback remain barriers. No production gate is enabled.
