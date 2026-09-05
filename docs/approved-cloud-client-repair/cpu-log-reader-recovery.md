# CPU recovery: cancel four stuck read-only log requests

Target: `costflow-prod`, Docker 26.1.3, daemon PID 1265. Read-only evidence on
2026-09-05 22:13–22:20 CST: host repeatedly 99% busy, daemon about 3.44 cores.
Two `/debug/pprof/goroutine?debug=2` reads identify four active tailfile scanner
stacks in `jsonfilelog.getTailReader`, each servicing a Docker logs request.
Four corresponding CLI readers have survived 22 hours to 6 days; three are
orphans. This narrows the active CPU mechanism to stuck log-tail reads. The
original trigger (for example external log truncation) remains unproven.

| PID | Parent | /proc start ticks | Verified command |
|---|---:|---:|---|
| 3092292 | 3092283 | 31281856 | docker logs --since 15m --tail 300 costflow-projection-job-executor |
| 3562356 | 1 | 75552553 | docker logs --since 2026-09-04T12:19:00Z --tail 200 0ce6b0cd5773f0251d794b649e652c02afe6cb16a954634b28a80d92551ce2b4 |
| 3570122 | 1 | 75563559 | docker logs --since 2026-09-04T12:19:00Z --tail 80 0ce6b0cd5773f0251d794b649e652c02afe6cb16a954634b28a80d92551ce2b4 |
| 3834901 | 1 | 76648767 | docker logs --since 20m --tail 2000 --timestamps supabase-auth |

Proposed action: recheck each exact PID, start ticks, executable `/usr/bin/docker`
and full argv; send SIGTERM to these four client processes only, in order.
Use a pidfd where available to prevent PID reuse. If any identity differs, stop
that target. No daemon/container/process-group signal, no log truncation,
database write, redeploy, or restart. These are read requests, not background
projection workers or database processes.

Readback: ensure the four readers and four scanner stacks exit, sample host and
daemon CPU over short windows, verify existing container running/health/start
identity and a read-only API health result. Failure does not authorize broader
signals or restart. Keep further maintenance separate.

Recovery: cancellation has no persisted business effect. If the operator still
needs one of these reports, request the same read with a bounded 10-second
timeout only after the tail-reader problem is resolved; do not automatically
restart the indefinitely stuck reads. Log files and container identities stay
unchanged, so remaining logs can be inspected without rolling back business data.

Prevention: bound every diagnostic `docker logs` call with a timeout; inventory
and remove only obsolete diagnostic readers after exact identity verification;
never externally truncate Docker-managed active log files. Configure supported
rotation at the next approved container recreation and read back actual values.

Reference: the matching [Moby v26.1.3 tail scanner](https://github.com/moby/moby/blob/v26.1.3/pkg/tailfile/tailfile.go)
checks context cancellation while scanning. Its EOF/no-progress path makes stale
reader size a plausible trigger; the server evidence does not yet prove that
trigger.

## Execution result

User explicitly authorized cancellation of the four listed readers. Each PID,
start ticks, executable and full argv was rechecked, then SIGTERM was delivered
using a pidfd (no PID reuse race). All four exited; tail scanner stacks went
from four to zero. Three-second CPU samples: before host 92.97%, daemon 3.263
cores; after host 24.12%, daemon 0.007 cores. All ten container running/health,
start and restart identities were unchanged. No container, daemon, logs or
business data was restarted or modified. The intervention confirms the stuck
tail requests as the immediate sustained CPU source; the original EOF/truncation
trigger and longer observation remain separate from this short-window result.

Follow-up: the business API internal /health endpoint returned HTTP 200 with
service costflow-business-api. Later short host samples showed 22-30% busy,
zero swap-in/out. This does not certify the unresolved request-memory path.
