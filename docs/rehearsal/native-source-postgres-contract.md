# Native auth with source-built PostgreSQL: integration contract

Preparation only, 2026-10-02. The integration writer checkpoint is clean
`1c8ece24f7916b934d08a96ee61fb5d971902591`, tree
`a3a412dfb88589057e80c6f35293c8e29c1a6176`. This document does not advance that
integration branch or activate CI. The PostgreSQL owner publishes the lifecycle
API separately; no provisioner files are edited by the integration writer.

This is the preserved initial contract. The API is now published at2b9ede77 and
the separate [inactive integration milestone](native-source-auth-integration.md)
implements that contract; its current preparation status supersedes the initial
dependency status below. Historical runtime qualification boundaries remain.

The qualified provisioner implementation reviewed here is
`0b2f1de6520535a0178df559c0f889a55c26757b`, tree
`36a55b191003c8c72b891947985dbf21a7d64c43`, on
`cloud/private-postgres-source-20261002`. Its reported qualification is
[run 37047075696](https://github.com/justintanghx/CostFlow/actions/runs/37047075696).
This inspection is not another runtime qualification or independent verification
of that run. Owner receipt preservation and the API publication commit are pending.

## Exact lifecycle needs

Names below describe capabilities, not a request for a second provisioner or a
new abstraction. Use the owner's published names when available.

| Capability | Required contract |
| --- | --- |
| Build | Official PG 15.8 source URL and SHA256 already pinned by the owner; private fresh prefix; OpenSSL and installed pgcrypto; no system install or Docker; preserve existing prerequisite and ownership checks. |
| Start | Foreground postmaster owned before readiness; fresh synthetic cluster and empty `costflow_shadow`; admin role `postgres`; UTF8/C locale; allocated IPv4 loopback port; no external listener. |
| Authentication | Caller-generated synthetic admin password passed in memory, never command argv, receipts or log tails; SCRAM for TCP at `127.0.0.1/32`; reject other host connections. Private local socket access may bootstrap the admin password. No global trust or inherited libpq routing. |
| Capacity | At least 16 max_connections, or another reviewed bound covering GoTrue pool2, PostgREST pool2, shipping business async/read pools2 each, independent SQL, readiness and reserved superuser slots. The provisioner's standalone max_connections8 is insufficient for that declared concurrency. |
| Endpoint | Return numeric host `127.0.0.1`, allocated port, database and admin role; password remains private. Require positive PID/start-ticks/executable/data/listener ownership proof before connecting and before service/session requests. |
| Lifetime | Keep the ready database alive across initialization and all provider/API checks. Start/readiness must return control to the caller. No background service, pg_ctl daemonization or callback that stops PG before the auth checks. |
| Verification | Reusable owned-live verification callable after start and before assertions, with sanitized PG source/build/runtime provenance and server version number150008. Do not infer ownership from an open port or pidfile alone. |
| Stop and cleanup | Stop registered services first, then owned foreground PG; retain the owner's PID reuse protection and detached-worker/process-group checks. Prove every PG process and listener absent before deleting files. On uncertain ownership preserve files and fail. Record literal deletion manifest digest, task/config absence and cleanup completeness. |
| Failure/receipt | Fixed sanitized error codes; resource handles registered before cancellation can arrive; cleanup after partial initialization, provider failure, timeout and interruption. An external text receipt survives owned-root deletion and cannot report passed when either cleanup fails. |
| Deadline | Expose an absolute work/cleanup deadline and a caller-controlled reserve covering both service and PG cleanup. Existing PG reserve30 seconds cannot cover retained native cleanup's possible five times15 seconds plus PG stop. Reserve at least120 seconds or establish tighter reviewed per-service stop bounds. |

Return a durable sanitized start/readiness snapshot that can be journaled before
schema initialization or providers: PID/start ticks, executable/data identity,
sole loopback listener, positive SQL version150008/fresh database, and valid/
wrong-password SCRAM results. Do not serialize private passwords or full DSNs.
The combined error boundary must preserve fixed owner `Blocked` codes as well
as native `RehearsalBlocked` codes; the retained native exception handler alone
would collapse owner failures to an unhelpful generic execution error.

The existing standalone `qualify()` is not the start API: it creates
`supabase_auth_admin`, the `auth` schema and pgcrypto, populates auth tables, and
stops PostgreSQL in its finally block. The native harness creates the same role,
schema and extension and requires empty public/auth tables. Either expose an
empty start independently or qualify in a separate disposable cluster; do not
weaken freshness or use IF NOT EXISTS to hide contamination. Availability of
pgcrypto means installed extension files, not an already-created extension in
the auth fixture. Authentication needs positive valid-password SQL and negative
wrong-password checks, not listener reachability alone.

## Adapter seams and retained assertions

Add a separate source-PG entry/backend using the published lifecycle. Keep the
existing native Docker and container profiles. Reuse the real native provider,
router and shipping API launch/check functions and retained session protocol.
Factor the shared post-database exercise narrowly if necessary; do not copy the
whole lifecycle or relax any real assertions.

Replace fixed port5432 DSNs only in the new endpoint-aware path. Numeric hostaddr
and connect_timeout are libpq controls; GoTrue/pgx must keep its query-free URI.
Do not pass hostaddr to pgx. Account for a loopback-port allocation race with
postmaster PID and sole-listener ownership proof. Providers must not join the PG
process registry: each owner stops its own resources, in provider/API-then-PG
order, while the combined receipt requires both cleanup proofs. Keep provider
artifacts and their working directories in a separately owned sibling root,
outside the PG task root. The PG owner's executable-or-cwd descendant inventory
would otherwise claim provider processes even with separate registries.

The retained provider component still checks actual user/login, shipping Admin
heartbeat, PostgREST readback, independent read-only SQL, malformed/anon/user JWT
denial and owned-session deletion. Preserve all15 shipping session checks,
69 auth migrations, six least-privilege role readbacks, shipping backend constructor
checks and five owned native process/listener checks. Keep the native malformed
GoTrue token contract403/bad_jwt and the retained container default401 unchanged.
Do not promote Kong, exact-container, full-stack, Supabase-image parity,
production, release, Windows or full-product qualification flags.

Run lifecycle construction/start on the main thread before asyncio execution;
the owner's single-thread and signal requirements must remain valid. Existing
native 300-second bounded_signals can bound the auth exercise, not the source
build. The outer budget must cover setup, build, auth and cleanup under one
30-minute job, without nested timers extending the outer deadline. Allocate a
cleanup reserve and restore handlers/timers in the intended order.
The retained bounded_signals restores a saved relative timer without subtracting
elapsed time. Do not nest it unchanged under the PG deadline: use an absolute
deadline-aware source-profile timer or no nested alarm, keeping the retained
native Docker profile's timer behavior separate.

## Frozen CI preparation contract

One standard ubuntu24.04 job, attempt 1, timeout 30 minutes, exact clean source
commit/tree and pinned Actions. Install only canonical existing hash locks with
Python 3.13.7, pip check, no cache. Acquire PG only from the owner's official URL;
acquire GoTrue 2.189.0 and PostgREST 14.12 only from the existing pinned official
release URLs, validating archive sizes/hashes and extractor member boundaries
before execution. Use fresh task-owned paths; no old environment artifacts.

Bound artifact acquisition redirects to official GitHub release infrastructure;
stop on denied access rather than bypass it. Preserve artifact source metadata,
archive/binary/migration hashes and runtime commit/tree in sanitized evidence.
Keep binaries, downloaded archives, build trees, credentials and raw provider
logs out of uploads. Cleanup acquisition/extraction roots too, not just PG/API
resources. Retain only explicitly selected text receipts, total at most 2 MiB,
for one day; no binary uploads or dependency/build caches.

Prepare an inactive activation-only workflow after code review, with a literal
false guard and empty activation/budget pins. Development pushes must not start
any workflow; no PR under this preparation because retained CI runs on PRs.
Only the parent may review final pins and a fresh account GitHubFree/$0 Stop
usage snapshot and activate one new branch. Historical billing evidence is not
fresh authorization. No purchases, sudo, system install, public ports, global
trust, private keys, production changes, DockerHub or Windows file edits.

## Current readiness

Saved environment preflight passed at prepared checkout e7a82530 with existing
Python 3.13.7, 113 applicable locked requirements, zero lock mismatches and pip
check passed; release_qualified=false. Separate checkout is pinned to the
integration checkpoint; existing extractor/native offline contracts 16 passed.
No service, source build, artifact acquisition or CI execution occurred here.

Implementation and frozen CI are blocked on the owner's published lifecycle API
commit and exact receipt-preserving integration pins. This contract publication
is ordinary development on a separate branch, not integration advancement.
Independent read-only review confirmed the fixture/auth/capacity differences and
the root-ownership/deadline constraints above. No runtime qualification is
claimed from that review or the passing offline contracts.
