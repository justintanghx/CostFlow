# Ten-service runner admission preparation, 2026-10-05

The useful resource path is the retained `postgres-linux` CI job's existing
once-per-job exact Supabase PG pull. Its step9 succeeded in run37277861168;
the job is now cancelled/completed, so this does not retain a usable runner.
Integration can schedule one serial ten-service stage in its next already
authorized job after that pull, conditional on fresh driver/free-space/cgroup
and included-minute readbacks. No workflow or Actions run was created here.

Deliverables:

- [Operator sequence and acceptance limits](../../../deployment/server-reference/TEN_SERVICE_CI_ACCEPTANCE.md).
- [Incomplete private-record template](../../../deployment/server-reference/ten-service.admission.template.json).
- [Read-only GitHub metadata](ci-readback.json), including success/cancellation
  scope and independently unknown runner/quota fields.
- [Five pinned vendor image configs/manifests](image-metadata.json); only bounded
  metadata was downloaded, no layer blobs. PG initializer and Supavisor's
  original process wrapper were verified by content hash.
- [Planning budget](budget.json):5GiB proposed acquisition ceiling,13GiB initial
  actual free,9GiB runtime admission and8GiB continuous reserve.3264MiB/2CPU
  container caps require4544MiB effective initial memory including reserves.
- [Validation record](validation.json) and focused JUnit.

The existing synthetic API entry now has `--ten-service-observe`,
`--ten-service-plan`, `--ten-service-snapshot` and `--ten-service-check`.
The observer accepts only the existing Linux CI job/repository, uses bounded
read commands and cached image inspect, and reuses the retained cgroup memory
helper. Private hashes and ownership/permission checks reuse the reference
compiler. It neither changes the compiler nor supplies a second stack executor.

The model tests validate proposed limits and rejection of VFS, missing quota,
stale/source-mismatched readbacks, incomplete image sets, missing initialization,
cross-run protocol proof bindings, unsafe network/mount/user/deadline behavior,
nonterminal jobs, reserve/sampling breaches and incomplete cleanup. These are
offline contracts; model successes are not runtime receipts. The consistency
check explicitly retains ten-service/protocol/production qualification as false.

The prior eight-service, Projection, Admin and15case/17row fresh-cluster/TLS
records remain historical evidence. The future stage must produce all ten
services in a common running window and fresh SQL/HTTP/Auth/TLS/jobs/retention
and owned cleanup results. These executions, actual peak/build scratch,
production parity/real-data restore, destination custody, deployment/rollback
and Lighthouse capacity remain unqualified.

Work was prepared on `prep/ten-service-runner-admission-20261005` from
`4e3f9080c2b05183a0d8157db88a496800efaced`, without merging or editing integration
refs. Saved e7 and Python3.13.7 were preserved. Private ordinary output expires
2026-10-12; no production dump/config/credentials enter Git or CI artifacts.
