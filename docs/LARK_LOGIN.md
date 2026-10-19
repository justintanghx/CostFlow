# International Lark login (disabled by default)

This staged integration lets a server-verified active employee sign in through
the system browser. The approved company rule gives Cost members `editor` and
other verified departments `guest`, with shared organization reads. It requires
a confirmed stable Cost department ID and explicit configuration. Until that
configuration exists, an employee without a matching policy sees a signed-in,
permissions-pending page with `/auth/me` and logout only.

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
   The Cost policy rejects missing/empty department proof. Legacy exact grants
   can admit identity with missing departments but grant no business access.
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

## Approved department policy and remaining configuration

The approved rule is: active employees in the configured company who directly
belong to the verified Cost department receive `editor`; other employees with
verified nonempty department membership receive `guest`. Multiple direct
departments including Cost still qualify for editor. The server reads the
configured Cost department using the same app tenant token and requires its
exact `open_department_id`, exact name `Cost`, and `status.is_deleted: false` on
every proof. A same-named department with another ID, an external tenant, or a
child department does not inherit Cost editing authority. Missing tenant,
employee status or department proof fails closed. No administrator role is
configurable in this policy, and Lark administrator status is ignored.

`LARK_COST_DEPARTMENT_POLICY_JSON` enables this rule only after the real Cost ID
has been confirmed. It requires `cost_department_id`, `editor_project_ids`, and
`organization_read: true`. Editor project IDs reuse the existing edit scope;
they must be explicit. Guest identities receive no editing projects. A shared
Lark guest guard rejects business writes before handlers or legacy personal
allow rules run. GET reads, the read-only project-mapping batch POST, diagnostics
submission and logout remain available. This does not change old password
guests' explicit personal-rule behavior.

The earlier `LARK_DEPARTMENT_GRANTS_JSON` exact-set mechanism remains compatible
for existing staged configurations/tests. It cannot be combined with the Cost
policy. It matches the entire department set, with no first-department selection
or privilege union, and defaults to no business grants. It is not the approved
company policy for this deployment.

CostFlow's retained read contract shares organization data with admitted
business users. `project_ids` restrict edit authority in existing paths; they
are not a promise that every read is filtered to those projects. Consequently
the Cost policy requires `organization_read: true`, which the user has approved.
Exact legacy grants also require that confirmation. Project editing scope never
promises department-private financial/project reads.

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
enabled, PostgreSQL persistence and explicit app/tenant/org/HTTPS configuration
are mandatory. OAuth user scopes and backend directory scopes are separate:

| Setting | Meaning |
| --- | --- |
| `LARK_APP_ID`, `LARK_APP_SECRET` | Company self-built international Lark app; secret exists only in backend environment |
| `LARK_TENANT_KEY` | Exactly one approved company tenant |
| `LARK_ORG_ID` | Existing CostFlow organization authority for that tenant; verify against the deployment's current single-organization model |
| `LARK_REDIRECT_URI` | Exact registered CostFlow HTTPS URL ending in `/auth/lark/callback`, with no query/fragment/userinfo |
| `LARK_LOGIN_SCOPES` | Leave unset or empty: `authen/v1/user_info` requires no user scopes; this minimal flow rejects every additional/nonempty user scope |
| `LARK_COST_DEPARTMENT_POLICY_JSON` | Approved Cost editor/other guest rule; absent by default until the real Cost ID and editor project scope are confirmed |
| `LARK_DEPARTMENT_GRANTS_JSON` | Legacy exact department-set policies; incompatible with Cost policy, default `[]` admits identity only |

A Cost policy object has `cost_department_id`, `editor_project_ids`, and
`organization_read`; its roles are fixed to editor/guest. No actual company IDs
are committed or configured. The real Cost department ID remains unverified
because the current account lacks access to AlphaX's administration console.
An existing authorized administrator must confirm its existence and stable ID;
do not infer that ID from its name or create a new department.
Legacy grant objects have `department_ids`, `role`, `project_ids`, and
`organization_read`. Editor project scope and existing edit/import/report rules
still require reviewed deployment configuration.

The desktop entry additionally requires device-private setting
`cloud.lark_login_enabled=1`; it is hidden by default. Changing that setting
cannot enable a disabled server. The existing version gate also protects start
and poll. The browser callback alone is exempt from the desktop-version header.

Before enablement, separately verify app availability for all employees,
permission to read each required field, and directory data range. App availability
does not prove that the app can read all employees' status/departments. Exact
backend tenant scope codes remain a deployment-console confirmation. An empty
OAuth user scope set grants no tenant-directory permission. The authorization
URL and code-exchange request both omit `scope`; state/S256 PKCE and the
server-side company/status/department checks remain mandatory. No mobile/email or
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
- [Get User Information](https://open.larksuite.com/document/uAjLw4CM/ukTMukTMukTM/reference/authen-v1/user_info/get): required scopes are None; unused sensitive fields have separate field scopes.
- [Official directory sample](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/samples/api/contact/v3/get_user_sample.py) and [status model](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/api/contact/v3/model/user_status.py).
- [Official department request](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/api/contact/v3/model/get_department_request.py) and [department model](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/api/contact/v3/model/department.py): tenant-authorized read and explicit stable ID/name/deleted proof.
- [Lark login guide](https://open.larksuite.com/document/server-docs/getting-started/authen-v1/build-login-free-system-) and [contact API overview](https://open.larksuite.com/document/uAjLw4CM/ukTMukTMukTM/reference/contact-v3).

Authorization uses `https://accounts.larksuite.com`; token/user/directory APIs
use `https://open.larksuite.com`. These are separate fixed hosts. See the
[official authorization-code guide](https://open.larksuite.com/document/common-capabilities/sso/api/obtain-oauth-code).
Feishu credentials/hosts
are not mixed with international Lark. These official implementation paths are
evidence, not a claim that all current endpoint/scopes have been validated in
the company's app.
