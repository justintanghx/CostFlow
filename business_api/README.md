# CostFlow Business API

This service is the first cloud-authoritative business layer. It is separate
from `admin_service`, which only manages GoTrue users, and from `ai_gateway`,
which only brokers AI calls.

## Initial scope

- reject old clients with `X-CostFlow-Client-Version`
- attach `X-CostFlow-Operation-Id` and `X-CostFlow-Diagnostics-Id` to every response
- authenticate users through Supabase GoTrue with the anon key
- expose an impact manifest so write code can decide which read models and jobs a mutation affects
- accept mutation dry-runs and contract-level mutation commits
- reject stale `base_revision` values before any write is accepted
- record redacted client diagnostics for later troubleshooting
- expose compute queue status and server-side queue limits
- keep FastAPI docs/OpenAPI disabled by default for production
- reject oversized request bodies before auth or routing
- temporarily lock login attempts by username/IP after repeated failures

## Server environment

```text
SUPABASE_URL=http://kong:8000
SUPABASE_ANON_KEY=
BUSINESS_DB_DSN=postgresql://costflow_business:***@db:5432/postgres
MIN_CLIENT_VERSION=2.2.2
BUSINESS_API_VERSION=0.1.0
VERIFY_TLS=1
BUSINESS_API_POSTGRES_ASYNC_POOL_MIN_SIZE=1
BUSINESS_API_POSTGRES_ASYNC_POOL_MAX_SIZE=8
BUSINESS_API_POSTGRES_ASYNC_POOL_TIMEOUT_SECONDS=5
DIAGNOSTICS_RETENTION_DAYS=180
AUDIT_RETENTION_DAYS=3650
MAX_WORKER_COUNT=2
MAX_INLINE_COMPUTE_MS=1500
DEFAULT_QUEUE_TIMEOUT_SECONDS=30
BUSINESS_API_ENABLE_DOCS=0
BUSINESS_API_MAX_REQUEST_BODY_BYTES=1048576
BUSINESS_API_LOGIN_LOCKOUT_ENABLED=1
BUSINESS_API_LOGIN_FAILURE_LIMIT=5
BUSINESS_API_LOGIN_LOCKOUT_SECONDS=900
BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS=3600
BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_AFTER_LOCKS=2
BUSINESS_API_LOGIN_FAILURE_WINDOW_SECONDS=900
BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3
```

`BUSINESS_API_ENABLE_DOCS=1` is for local debugging only. Production and
staging cutover checks must expect `/docs`, `/redoc`, and `/openapi.json` to
return 404.

Login lockout is intentionally temporary. A username or source IP is locked for
15 minutes after 5 failures in the default window; repeated lockouts escalate to
1 hour. The API returns generic login failures so backend details, stack traces,
paths, and keys are not exposed to callers.

Production trusts forwarded client addresses only when the Business API's
direct peer is the exact Kong container address `172.18.0.3`. The public Nginx
ingress must overwrite, rather than append to, `X-Forwarded-For` with
`$remote_addr`; the maintained directives are in
`nginx-forwarded-client-ip.snippet.conf`. Every deploy or Business API recreate
must first validate the enabled `costflowx.conf`, its Nginx syntax, and prove that
`172.18.0.3` is Kong on the active Compose network, then read back the exact
`BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3` value from the running Business API
container. A rollback must preserve and reverify the same invariant; restoring
an older environment or Compose file must not silently remove it.

## 2.2.2 cloud runtime authority

PostgreSQL is the sole shared-business authority. The shipping desktop has no
shared-business SQLite read/write/fallback path, does not construct
`SyncEngine`, and does not enqueue `sync_queue`; local persistence is limited
to the explicit device-private allowlist. Business snapshots remain blank and
edits disabled until the online revision/hash binding is verified.

Migration `031_cloud_runtime_authority.sql` closes the server side of the final
cloud-only desktop runtime:

- authenticated sessions remain active until revoked or ended; token validation
  and refresh remain required, without a seven-day absolute session deadline;
- `/runtime/snapshots` publishes one complete, revision-bound
  `cloud_ui_snapshot.v1` envelope instead of exposing a partial 500-row page.
  Organization scope covers all 14 desktop views, and project-budget rows and
  widget payloads retain their exact project identities. Every row crosses the
  single `runtime_presentation.v1` identity/hierarchy/merge/footer validator;
  duplicate, orphaned or structurally drifting rows fail closed;
- `/events` replays durable PostgreSQL change events from `Last-Event-ID` and
  streams new `LISTEN/NOTIFY` events without proxy buffering. Organization
  subscriptions combine only `__org__` events and the caller's authorized
  project events. Mutation-backed frames carry the durable
  `client_mutation_id`; import and other non-mutation frames carry an empty
  value;
- typed mutations use field/row/collection revisions, idempotency keys and
  authoritative conflict metadata;
- every registered compute job has a persisted-output handler, including
  source fingerprints, contract rollups and server-created cost-report
  snapshots;
- `apply_ai_cost_analysis` accepts only `analysis_id` and
  `expected_analysis_revision`. The worker locks the server analysis, rebuilds
  the authoritative split hierarchy from `rows_json`, advances the analysis
  revision, rebuilds projections, and emits one durable event per affected
  project. Authorized project scope comes from the authenticated user context,
  not the client job payload;
- payment and metrics publish their own native runtime rows; project-budget and
  cost-report publish their own JSON widget payloads. None may substitute a
  shared cost-summary record. Retained metrics edits carry typed cloud mutation
  descriptors and never write a local dictionary or SQLite row;
- all async PostgreSQL components share one bounded pool and report pool-wait
  metrics; source transaction pages use revision-bound keyset cursors and
  reject the retired nonzero offset. Derived analysis rows are bounded and
  reused only for the same organization/view/exact projection revision/scope
  hash after per-page metadata validation;
- source snapshot manifests and their rows are read in the same repeatable-read
  transaction. Migration 031 backfills manifests for existing source snapshots;
- change-event history and diagnostics are pruned at 180 days by the single
  daily, resource-bounded compose retention worker.
- migration 033 adds durable compute-job stages/counters and cancellation
  timestamps. `POST /jobs/{job_id}/cancel` is owner-or-admin and scope checked;
  queued work is cancelled atomically, while active work is observed on a
  separate control connection within one second and its domain transaction is
  rolled back before an output revision can be published.
- migration 034 adds the partial composite leaf index used by project-scoped
  flow, metrics, payment and cost-summary reads. It preserves the existing
  immutable projection rows while making selective project predicates the
  indexed production path.
- migration 036 persists each complete project-rollup output as an immutable
  revision-bound row set plus row count and canonical content hash. Scoped
  source/project/split/cost mutations recompute only affected projects and copy
  unchanged projects forward before atomically advancing the current pointer;
  stale workers cannot publish over a newer revision.
- every complete runtime snapshot binds `financial_contract.v1` from the
  persisted project-rollup rows for the exact authorized project scope. The
  seven shared financial metrics therefore retain one revision and hash across
  all 14 views; duplicate project identities and metric drift fail closed with
  structured row-key evidence instead of a hash-only error.
- the cost-code projection publishes `contract_links.v1` in the same canonical
  snapshot, with PostgreSQL contract id/name/preview/download URLs and an exact
  link revision. Pagination fails closed if those links change mid-snapshot;
  desktop callers never consult a local contract DAO.

Migration `042_ramp_identity_v2.sql` adds the approved full-form Ramp contract:

- `other_ramp` and `construction_ramp` each validate their own headers, then
  normalize into one Ramp business collection;
- `Receipts Link` is the required parent identity; an optional
  `Transaction Link` must be byte-for-byte equal when present;
- stable fingerprint, persistent occurrence ordinal, canonical-content hash
  and raw-row audit hash have separate roles;
- preview/confirm is collection-revision bound and unresolved duplicate
  ambiguity cannot write;
- exact full-file retransmission may create an audit receipt but creates no
  source row, business revision, projection or compute job;
- form-scoped retirement preserves source history and manual overlays rather
  than physically deleting them.

Formal 2.2.2 BUSINESS evidence uses the composite Oracle: exact 2.1.27 only
for project/vendor/Cost Code recognition, exact 2.2.0 P1 for other calculation
and user behavior, then approved 2.2.2 overrides. It compares the raw,
revision-bound shipping surfaces for all fourteen views—including the four
widget presentations—rather than treating producer-synthesized view JSON as
runtime proof.

Migration 031 is deliberately an additive release migration, not a replacement
for the approved production business-schema baseline. It creates only the
explicitly measured schema gaps (`business_source_metadata`, the knowledge,
reconciliation and AI-analysis targets, source version/import history, report
definition/revision/snapshot targets, and labor rules/entries) and adds the
2.2.2 revision/tombstone columns to bridge tables. Production readiness then
machine-checks the exact 25-table authority baseline contract enumerated in
`business_api.app`; it does not infer readiness from a partial or similarly
named schema. The policy-driven real-PostgreSQL cutover matrix must prove all
39 target tables, primary keys, required insert columns, and tombstone
capability on a schema clone before cutover.

`full_cloud_cutover_policy_v1.json` is the server-contained policy used for
cutover checks (66 policies covering 39 targets). Release validation restores
the exact production dump into an isolated PostgreSQL database, verifies every
dump `TABLE DATA public` entry, applies the candidate migration chain there,
and runs the focused runtime-role tests against that clone. It never applies a
candidate migration or test mutation to production.

The operator-only cutover journal stores both before-image and post-apply
content hashes. A committed rollback must first prove every current target row
still equals the recorded post-apply hash; a mismatch is a mandatory stop, not
a best-effort restore. The journal has no desktop API route or runtime-role
grant.

Keep `MIN_CLIENT_VERSION=2.2.1` during the backward-compatible server rollout.
Raise it to `2.2.2` only after the signed 2.2.2 feed is reachable and both
isolated clients pass post-update smoke.

## Local run

```powershell
pip install -r business_api/requirements.txt
uvicorn business_api.app:app --host 127.0.0.1 --port 8080
```

Apply `business_api/sql/001_phase1_schema.sql` before setting
`BUSINESS_DB_DSN`. Without `BUSINESS_DB_DSN`, the service uses an in-memory
repository for offline contract tests only.

The 2.2.2 desktop must fail closed when the session or manifest cannot be
validated. It may not display unverified business cache data or fall back to a
local business write. Edits go through this API with an expected granular
revision; the API rejects stale writes before accepting a mutation.


## Hash-locked Business dependency preparation

The ten direct requirements remain byte-for-byte unchanged. `requirements.constraints`
selects 35 compatible versions from the frozen application `cloud-dev.lock`; that
application lock is not copied into the Docker context. `requirements.lock` contains
the complete exact, hash-bound closure, including standard uvicorn and psycopg binary/
pool extras and platform markers (35 distributions, 34 active on Linux CPython).
All generated package/version/hash sets are subsets of that frozen lock.

`requirements.lock.json` binds input/constraint/lock SHA256, uv0.12.19 and official
PyPI generation source. Business targets Linux amd64 **CPython3.13.16**, as observed
in the existing partial startup record; Admin/AI still target **3.12.15**. The partial
startup package list is not a complete lock. No dependency version was upgraded.

From repository root, regenerate only after explicit review of input/constraint changes:

```sh
uv --cache-dir /tmp/costflow-service-lock-cache-20261007 pip compile business_api/requirements.txt --constraint business_api/requirements.constraints --universal --python-version 3.13.16 --generate-hashes --only-binary :all: --index-url https://pypi.org/simple --no-python-downloads --no-config --output-file business_api/requirements.lock
```

The Dockerfile preserves FROM and source ARG/ENV/LABEL order, the dependency layer
before source identity and source copies, both Business/costflow contexts and CMD.
Projection and retention retain the same Business image and existing entry modules.
The application seven-input manifest, historical runtime reference and receipts are
unchanged; this changed Dockerfile intentionally returns `artifact_changed` against
the old artifact binding. Historical native/base/image qualification is not inherited.

[Bounded development verification and retained failure](requirements.lock.validation.json):
8 Business lock/mutation/extras/Docker/reference contracts passed; 3 explicit service
target checks passed (including rejection of the Admin Python target for Business).
A new owned venv on existing CPython3.13.7/x86_64 installed the original lock with
require-hashes and wheel-only flags (exit0), pip check passed, all34 active versions
matched, and actual Business/projection/retention entries imported (exit0). The first
import command used a nonexistent projection module name and failed; that command
error was retained, corrected to `business_api.compute_projection_jobs`, and only the
source import was repeated. All owned venv/scratch files were individually inventoried
and removed. No shipping3.13.16 runtime acquisition was attempted. These observations
prove development compatibility only, not a Docker build, base image, real worker/DB
execution, full product gate or native ten-service qualification.
