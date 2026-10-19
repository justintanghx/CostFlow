# International Lark login (disabled by default)

This staged integration lets a server-verified active employee sign in through
the system browser. An employee without an exact department policy sees a
signed-in, permissions-pending page. That identity can use `/auth/me` and logout;
all business reads and writes are rejected before their handlers run.

Password/GoTrue login remains available. No application, consent, production
configuration, deployment or production migration is authorized by this change.

## Entry and authority

1. The desktop calls `POST /auth/lark/start`. The server creates a five-minute
   transaction with separate random state, PKCE verifier and polling secret.
   Only the polling secret goes to the initiating desktop. Only state and an
   S256 challenge go to the browser authorization URL.
2. Lark redirects to the configured CostFlow HTTPS `/auth/lark/callback`.
   PostgreSQL atomically consumes state before the server exchanges the code.
   This is an authorization-code flow, not OIDC: no unverified ID token,
   discovery document, JWKS or nonce assertion is used.
3. The server obtains `tenant_key` and `open_id` from authenticated `user_info`,
   verifies the configured company tenant, and queries its directory with the
   app's server-only tenant token. The employee must be activated and explicitly
   not frozen, resigned, exited or unjoined. Missing status fields deny admission.
   Missing department fields can admit identity but grant no business access.
4. `POST /auth/lark/poll` accepts only the secret held by the initiating desktop.
   A ready transaction is consumed once, including across concurrent workers.
   Membership is proved again before the server issues a random opaque CostFlow
   bearer and a session UUID. Neither the browser response nor any URL contains
   app secrets, Lark tokens, the polling secret or CostFlow bearer tokens.
5. The desktop validates `/auth/me` before publishing a mapped business session.
   It retains the existing login-attempt ownership/cancellation fence. Pending
   identities open a page with sign-out and no business entry. Lark credentials
   and refresh tokens are never stored on the desktop; this first version
   requires browser sign-in again after restart or the one-hour session limit.

The server stores bearer/state/polling **hashes**, not their raw values. The
short-lived PKCE verifier is restricted to the backend transaction table and
cleared after callback. No email, phone or client-supplied department is an
identity or permission proof. Provider error bodies and tokens are not returned
in diagnostics. Callback text is static with no-store/no-referrer headers.

## Existing session and account checks

`087_lark_login.sql` adds identity, transaction and token-hash tables. It does
not modify GoTrue users, issue GoTrue JWTs, copy a signing secret or broaden
direct `cloud_sessions` insert privileges. A fixed-search-path security-definer
function registers only a known Lark identity in `cloud_sessions`, in the same
transaction as the opaque session row. Every Lark business request then passes
the existing `SessionChecker`, expected-user and account-security checks.
Existing administrator force-offline actions therefore still revoke Lark
sessions. Logout revokes both the opaque session and the existing session row.
Authenticated Lark heartbeats update the original `last_seen_at` through a
second restricted function, conditional on both records remaining active. It
never clears revocation, including in a concurrent heartbeat/revoke race.

The external unique key is `(provider, tenant_key, app_id, open_id)`. A new
identity receives a new internal UUID. Existing email/name matches are ignored.
There is no public account-link endpoint. Preserving an existing UUID requires
a separately approved administrator migration with evidence, or a future flow
proving both the original account and a fresh Lark identity. Such a migration
must revoke existing sessions, preserve the UUID, record `administrator_verified`
and check existing password/security restrictions. It must not inherit old roles.

## Department policy and business decisions still needed

Policies use stable `open_department_id` values and match the **entire** employee
department set. Ordering and duplicates do not matter. An additional/unmapped
department, an unknown role, a missing rule or a conflicting configuration never
silently selects the first department or unions privileges. No policy grants
CostFlow administrator/super-administrator privileges; Lark administrator status
is ignored. Supported mapped roles reuse `guest`, `editor`, `special_editor`.

CostFlow's retained read contract shares organization data with admitted
business users. `project_ids` restrict edit authority in existing paths; they
are not a promise that every read is filtered to those projects. Consequently
each Lark grant must explicitly set `organization_read: true` to enable business
access. Omitting that confirmation leaves the employee signed in with pending
permissions. A requirement to hide financial/project reads by department needs
an additional business decision and shared read-authorization change; no such
policy is invented here.

Every authenticated request re-reads directory status and departments. There
is no stale permission cache. Inactive/deleted/invisible employees and changed
department/policy proofs revoke all sessions for that external identity and
require sign-in again. Provider outage denies requests without treating an
unproven outage as a definite departure. Existing desktop heartbeat/session-loss
handling recognizes the new terminal codes.
An established Lark SSE stream repeats authorization before each business frame
and heartbeat and closes when proof, expiry or revocation fails. This also
prevents a long-lived connection from extending the one-hour session lifetime.
The identity-only page confirms explicit sign-out asynchronously; failure keeps
the page open with a sanitized diagnostic and retry. Cancellation cleanup remains
best-effort and server expiry remains authoritative.
Disabling the feature blocks authentication but does not revoke stored sessions;
an unexpired credential can work again after re-enablement. A disabled-service
response therefore never confirms remote sign-out. Explicit sign-out retains
the receipt and visible retry until revocation/expiry is confirmed. Cancelling
the local login UI is separate from confirmation that the server session ended.

Directory events may later improve
idle-session latency, but are not accepted by this version: no unverified event
webhook can mutate authorization.

## Configuration contract (do not enable before acceptance)

Server flag: `BUSINESS_API_LARK_LOGIN_ENABLED=0` by default. When explicitly
enabled, PostgreSQL persistence and all following settings are mandatory:

| Setting | Meaning |
| --- | --- |
| `LARK_APP_ID`, `LARK_APP_SECRET` | Company self-built international Lark app; secret exists only in backend environment |
| `LARK_TENANT_KEY` | Exactly one approved company tenant |
| `LARK_ORG_ID` | Existing CostFlow organization authority for that tenant; verify against the deployment's current single-organization model |
| `LARK_REDIRECT_URI` | Exact registered CostFlow HTTPS URL ending in `/auth/lark/callback`, with no query/fragment/userinfo |
| `LARK_LOGIN_SCOPES` | Space-separated scope codes confirmed in the app console; deliberately no guessed default |
| `LARK_DEPARTMENT_GRANTS_JSON` | List of exact department-set policies; default `[]` admits identity only |

A policy object has `department_ids`, `role`, `project_ids`, and
`organization_read`. No actual company IDs or business mappings are committed.
Both department and project IDs must be nonempty, explicit strings. An editor
policy must also be reviewed against existing per-user edit/import/report rules.

The desktop entry additionally requires device-private setting
`cloud.lark_login_enabled=1`; it is hidden by default. Changing that setting
cannot enable a disabled server. The existing version gate also protects start
and poll. The browser callback alone is exempt from the desktop-version header.

Before enablement, separately verify app availability for all employees,
permission to read each required field, and directory data range. App availability
does not prove that the app can read all employees' status/departments. Exact
scope codes remain a deployment-console confirmation. No mobile/email or
directory-write scope is requested by code. Confirm current Lark endpoint support
and exact callback registration in an approved nonproduction app. Configure
gateway rate limits on start/poll and redact callback query strings in access
logs; state/code necessarily arrive in the provider's callback query.

Apply migration 087 only through the existing reviewed migration process.
Rollback begins by turning the server flag off, which immediately rejects opaque
Lark credentials while retaining old password login. Retain identity/session
records for approved investigation and rollback; do not drop shared account or
business data. Expired transaction/session cleanup is bounded to these new
tables during new sign-ins; the existing session retention process still owns
`cloud_sessions`.

AI Gateway, Admin user-management and MFA APIs still verify GoTrue tokens.
This initial Lark bearer is accepted only by Business API, and no bridge or
administrator privilege is implied for those separate services. Their Lark
support requires explicit authorization contracts before feature enablement.

## Official implementation evidence

- [Lark's OAuth implementation](https://github.com/larksuite/lark-openapi-mcp/blob/main/src/auth/provider/oauth.ts): authorization `/open-apis/authen/v1/authorize`, token `/open-apis/authen/v2/oauth/token`, S256.
- [Official user-info model](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/api/authen/v1/model/get_user_info_response_body.py): tenant and stable identity fields.
- [Official directory sample](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/samples/api/contact/v3/get_user_sample.py) and [status model](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/api/contact/v3/model/user_status.py).
- [Lark login guide](https://open.larksuite.com/document/server-docs/getting-started/authen-v1/build-login-free-system-) and [contact API overview](https://open.larksuite.com/document/uAjLw4CM/ukTMukTMukTM/reference/contact-v3).

Authorization uses `https://accounts.larksuite.com`; token/user/directory APIs
use `https://open.larksuite.com`. These are separate fixed hosts. See the
[official authorization-code guide](https://open.larksuite.com/document/common-capabilities/sso/api/obtain-oauth-code).
Feishu credentials/hosts
are not mixed with international Lark. These official implementation paths are
evidence, not a claim that all current endpoint/scopes have been validated in
the company's app.
