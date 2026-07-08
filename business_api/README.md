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
MIN_CLIENT_VERSION=2.2.0
BUSINESS_API_VERSION=0.1.0
VERIFY_TLS=1
DIAGNOSTICS_RETENTION_DAYS=90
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
```

`BUSINESS_API_ENABLE_DOCS=1` is for local debugging only. Production and
staging cutover checks must expect `/docs`, `/redoc`, and `/openapi.json` to
return 404.

Login lockout is intentionally temporary. A username or source IP is locked for
15 minutes after 5 failures in the default window; repeated lockouts escalate to
1 hour. The API returns generic login failures so backend details, stack traces,
paths, and keys are not exposed to callers.

## Local run

```powershell
pip install -r business_api/requirements.txt
uvicorn business_api.app:app --host 127.0.0.1 --port 8080
```

Apply `business_api/sql/001_phase1_schema.sql` before setting
`BUSINESS_DB_DSN`. Without `BUSINESS_DB_DSN`, the service uses an in-memory
repository for offline contract tests only.

The desktop client should treat offline mode as read-only. Edits must go
through this API with a `base_revision`; the API rejects stale writes before
accepting a mutation.
