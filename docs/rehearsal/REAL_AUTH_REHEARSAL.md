# Real authentication/session rehearsal: offline preparation

Base source: `fd3e1b43c22283a01a2cd1c451cd15c25db88563`. This is a
protocol component and blocked CLI, not a provisioned or accepted auth stack.
No registry requests, image pulls, provider traffic or service startup occur
when printing the plan or refusing `--run`. Contract doubles prove only harness
assertions and failure handling, never GoTrue/Kong/PostgREST acceptance.

`real-auth-images.json` records owner-observed GoTrue v2.189.0, Kong 3.9.1 and
PostgREST v14.12. Their digests remain unresolved. The cached ordinary PostgreSQL
15.8 image is distinct from owner-observed Supabase PG15.8.1.085. Its recorded
150008 version does not establish GoTrue schema/migration/role compatibility;
that remains an explicit runtime blocker. Do not silently substitute .086,
Supavisor, a mocked auth backend, a NoopSessionChecker or SQL-seeded sessions.

```sh
/workspace/CostFlow-Recovery-venv/bin/python -B scripts/real_auth_rehearsal.py
/workspace/CostFlow-Recovery-venv/bin/python -B scripts/real_auth_rehearsal.py --run
# First command is an offline plan; second exits 2 without runtime activity.
```

The protocol uses synthetic generated `rehearsal_*@costflow.local` users and
passwords held only in memory. Proposed Kong routes (not verified configuration):
`/auth/v1` -> real GoTrue, `/rest/v1` -> real PostgREST, `/admin` -> shipping Admin,
`/business` -> shipping Business API. Prefixes must be stripped appropriately.
Each Business request carries the shipping `X-CostFlow-Client-Version: 2.4.6`
header required by its middleware. Business API error codes are top-level;
Admin error codes use FastAPI `detail.code`. It creates the synthetic user through GoTrue admin API, tests a bad password,
logs in through Business API, validates the bearer through GoTrue, rejects
missing/unknown actor sessions, then sends the shipping Admin heartbeat.
Heartbeat must write through PostgREST; independent REST and SQL readbacks must
agree before a protected request is accepted. Business logout must persist
`revoked_at`; subsequent protected requests and heartbeat must reject that
session. This proves local actor-session revocation, not global JWT revocation.

Remaining runtime work, under separate coordinated execution after legitimate
registry recovery (conservative window: no image request before 20:00 UTC on
2026-10-02):

1. Resolve/download immutable identities on the normal authorized route and
   read back local platform, RepoDigest and image ID. Preserve cached PG/evidence.
2. Implement and independently review the runtime adapter; manifest booleans
   cannot authorize execution. The current CLI always blocks even if all are
   changed to true. The protocol function is an internal component, not a safe
   standalone live entrypoint.
3. Provision only task-owned disposable containers/internal network, tmpfs PG,
   ephemeral JWT/key configuration and synthetic data. Publish gateway/DB ports
   only on 127.0.0.1; prohibit host networking, global trust, production routes,
   public ports, persistent volumes, production credentials and paid resources.
4. Verify actual PG150008 and GoTrue schema migrations/roles/extensions, shipping
   cloud_sessions schema/permissions, service_role REST access, database-backed
   API session/security stores, active session enforcement, and same database
   identity across provider/REST/Admin/API/SQL readback. Record exact source tree,
   lock hashes, native dependency versions and owned service identities.
5. Verify real service health, Kong route/prefix/key-auth behavior (including
   missing/wrong API-key rejection) and least privilege; disable proxy inheritance
   for loopback probes. Bind the independent SQL callback to this verified PG,
   never an arbitrary supplied DSN. Sanitize failures; no response bodies/tokens.
6. Execute the protocol with existing locked dependencies; write sanitized
   evidence outside the repo. Prove scoped cleanup on success, startup failure,
   interruption and signal, preserving unrelated containers and cached images.

No workflow files are changed here. Publishing this non-main development branch
matches none of the checked repository push filters; no PR/dispatch is created.
External webhook behavior remains outside that repository trigger inspection.
Coordinate with the integration writer before merging Windows workflow changes.
