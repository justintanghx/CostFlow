# International Lark login (disabled by default)

This staged integration lets a server-verified active employee sign in through
the system browser. The approved company rule gives Cost members `editor` and
other verified departments `guest`, with shared organization reads. An explicit
alternative uses membership of the verified cost group only after a full-company
directory check confirms that Cost does not exist. It requires a confirmed stable
department or chat ID and explicit configuration. Until that
configuration exists, an employee without a matching policy sees a signed-in,
permissions-pending page with `/auth/me` and logout only.

Password/GoTrue login remains available. No application, consent, production
configuration, deployment or production migration is authorized by this change.

The separately approved AlphaX app configuration and default-off backend overlay,
actual deployment gaps and rollback are recorded in
[LARK_BACKEND_WIRING.md](LARK_BACKEND_WIRING.md). That wiring remains undeployed
and requires a reviewed existing project edit scope and private backend credential.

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
   Both editor policies reject missing/empty department proof. Legacy exact grants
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

`LARK_EDITOR_POLICY_JSON` selects exactly one mode. Department mode requires
`{"mode":"department","cost_department_id":"verified-id","editor_project_ids":["approved-project"],"organization_read":true}`.
Chat mode requires
`{"mode":"chat","chat_id":"oc_verified-id","tenant_key":"verified-company","cost_department_absence_confirmed":true,"editor_project_ids":["approved-project"],"organization_read":true}`.
These are placeholders, not deployment values. Chat mode is allowed only after
authoritative whole-company enumeration proves Cost absent; inaccessible or
incomplete department data does not meet that condition. A failed department
lookup never switches modes. A chat name or group email is not a chat ID;
optional `display_name` is descriptive only. The chat tenant must match the
configured company. Modes, legacy Cost policy and exact grants cannot be combined.

Chat proof uses the app's Tenant token with
`GET /im/v1/chats/{chat_id}/members`, requesting `member_id_type=open_id`.
The Bot must belong to that exact group. Every page must be complete and have a
stable member total, explicit pagination state, unique member IDs and a tenant
for each member. Security truncation, missing/looping pages, the 100-page/10,000
member budget or a ten-second overall deadline rejects proof. No early match
grants access. Only the current employee's app-scoped open ID and exact company
tenant qualify; other fully verified employees receive guest. Names and other
members' details are not stored. No messages are queried.

The `is_in_chat` endpoint has different token semantics: a Tenant token checks
the Bot, not the employee. This implementation deliberately uses the paginated
Tenant member list rather than introducing storage/refresh of employees' Lark
User tokens. The OAuth User token is discarded after callback verification.
Each request and SSE proof repeats the selected membership check; leaving the
group or changing the configured target invalidates existing sessions. Bot
removal, disabled app or rejected scopes cannot become an editor grant.
Network failures, rate limits and service outages deny the request without
using stale membership or claiming a definite employee departure.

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
| `LARK_EDITOR_POLICY_JSON` | Explicit department or chat mode; absent until target, company and editor scope are verified |
| `LARK_COST_DEPARTMENT_POLICY_JSON` | Approved Cost editor/other guest rule; absent by default until the real Cost ID and editor project scope are confirmed |
| `LARK_DEPARTMENT_GRANTS_JSON` | Legacy exact department-set policies; incompatible with Cost policy, default `[]` admits identity only |

A Cost policy object has `cost_department_id`, `editor_project_ids`, and
`organization_read`; its roles are fixed to editor/guest and department mode
requires a verified stable Cost department ID. The staged AlphaX profile uses
verified public app, tenant and chat IDs in chat mode after a complete company
department listing established that Cost is absent. Its editor project scope
is explicitly `all_active_org_projects`, resolved on the server for every
authentication; production configuration is unchanged. This mode is restricted
to the verified AlphaX app/tenant/group and existing `local` organization. Empty
catalogs give read-only access and directory errors deny the request. Static
project-list mode still requires a nonempty exact list; the two modes cannot mix.
App developers can configure Contacts data range through the normal developer
console; a denied administration-console route is not evidence that this is
impossible. Verify the effective all-member range, then enumerate root department
`0` children with `fetch_child=true` and all pages (`page_size` at most 50).
Only that authoritative complete result can establish absence. Do not infer an
ID from a name, treat limited search's "No data" as absence, or create a department.
Legacy grant objects have `department_ids`, `role`, `project_ids`, and
`organization_read`. Editor project scope and existing edit/import/report rules
still require reviewed deployment configuration.

In 2.4.7 the desktop entry is visible by default; device-private setting
`cloud.lark_login_enabled=0` hides it explicitly. Changing that setting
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

Required Tenant field scopes include `contact:user.department:readonly`,
`contact:department.base:readonly` and `contact:user.employee:readonly`.
The employment scope is Lark's bundled permission for employee status and
`enterprise_email`; the backend reads only status, name and department IDs and
does not use email for account linking. Whole-company discovery additionally
uses `contact:department.organize:readonly`. Chat discovery uses `im:chat:read`
and runtime membership proof uses `im:chat.members:read` with Bot capability.
No message, contact-write, phone or gender permission is needed. Scope requests,
app availability and Contacts range changes may require a published version and
organization review; a saved or Under Review version is not an effective grant.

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
- [List group members](https://open.larksuite.com/document/server-docs/group/chat-member/get), [membership query](https://open.larksuite.com/document/server-docs/group/chat-member/is_in_chat) and [chat ID guide](https://open.larksuite.com/document/server-docs/group/chat/chat-id-description): fixed chat ID, Tenant/User distinctions and complete member proof.
- [Lark login guide](https://open.larksuite.com/document/server-docs/getting-started/authen-v1/build-login-free-system-) and [contact API overview](https://open.larksuite.com/document/uAjLw4CM/ukTMukTMukTM/reference/contact-v3).

Authorization uses `https://accounts.larksuite.com`; token/user/directory APIs
use `https://open.larksuite.com`. These are separate fixed hosts. See the
[official authorization-code guide](https://open.larksuite.com/document/common-capabilities/sso/api/obtain-oauth-code).
Feishu credentials/hosts
are not mixed with international Lark. These official implementation paths are
evidence, not a claim that all current endpoint/scopes have been validated in
the company's app.

### Signed-in display profile

The existing verified directory response supplies the employee name and optional
`avatar.avatar_72`; no additional OAuth scope or directory request is added.
The desktop shows the name in the account button and sidebar, and downloads the
public HTTPS Lark-CDN avatar asynchronously (5 seconds, 512 KiB maximum, no
redirects or authentication headers). Missing or failed images retain the default
icon. Profile changes do not change permission proofs, and account changes clear
the previous image. Older servers remain compatible with the default icon.
