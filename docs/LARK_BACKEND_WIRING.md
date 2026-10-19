# AlphaX Lark backend wiring: prepared, disabled, not deployed

This is the optional connection of the approved existing assistant app to the
staged Lark implementation. It does not authorize production service changes,
migration 087, image publication, callback registration or account migration.
The underlying flow and permission rules are in [LARK_LOGIN.md](LARK_LOGIN.md).

## Verified non-secret inputs

On 2026-10-19, the official Lark console/API verified:

- App `cli_aa87c1d0d1355ed4`, AlphaX, version 1.0.1 Released/Approved.
- Company tenant `122f944ae88f175a`.
- Fixed group `oc_3bdfe3ab137a0ecae7c3b22d378f7fcf`, name 成本沟通群, internal.
- The old app's Tenant-mode Bot is in that group; member list is complete and
  not security-truncated. This is separate from proving an employee's membership.
- Complete root-recursive department enumeration: 50 + 29 = 79 unique IDs,
  terminal `has_more=false`, no exact or case-only Cost department.
- The five approved read scopes are Added, Availability is All, Contacts is
  All members; original scopes and persistent assistant events are retained.

The resulting policy mode is explicitly `chat`, never an API-failure fallback.
Other active, verified company employees are guests. Existing employee status
proof, current membership and app/tenant/open-ID identity checks remain required.

## Existing organization and project contract

Production was inspected using a READ ONLY transaction, without credentials,
personal identifiers, financial records or user-account names in the output.
`cloud_project_master` has one active organization, **local**, with **438** active
projects. The retained mutation code also uses `ORG_ID = "local"`; setting
`LARK_ORG_ID=AlphaX` would not create a new tenant model. The optional overlay
therefore explicitly binds the verified Lark tenant to the existing `local` authority.

Existing editor metadata has two project declarations: nine accounts with `[]`
and three with `["S0062"]`. These are observations, not a mapping for the group.
Role permission defaults and the independent `UserContext.project_ids` checks are
different layers: `_require_project_access` and PostgreSQL `_require_project`
still require an explicit matching project ID for the relevant edits. There is no
wildcard or automatic parent/child expansion in that claim check.

Do not copy a person's scope, infer a parent/child definition or bind an existing
UUID by email. The approved group rule uses explicit
`editor_project_scope: all_active_org_projects`, restricted to the verified
AlphaX app/tenant/group and existing `local` organization. After every successful
employee/group proof the backend reads current non-deleted project identities
from that organization. New canonical projects join on the next request; removed
projects disappear without changing the stable session policy proof. Empty catalogs
make the user read-only; errors reject the request with no cached editor grant.
No owner-maintained ID list or implicit empty-list wildcard is used. Static
exact-list policies remain supported and cannot be combined with this mode.
The shared organization
read approval is not a promise of project-private reads. The group's role is
the retained editor role, never administrator; its existing import/report rules
remain the same. Nonmember Lark guests retain the strict business-write guard.

## Production deployment and credential destination

Read-only Docker labels identified the existing Compose working directory:

`/home/ubuntu/supabase/docker`

The current Compose chain has many retained image/repair overrides. Preserve its
**entire current ordered chain** from the live container labels and qualify the
new immutable candidate with the release owner; do not replace it with the base
compose file or reconstruct it from old documentation. The observed API image
was `sha256:d934572c0170215df72183a59cac8991d8cd37084301fdf96674a243c6bde0af`.
Re-read current and rollback identities immediately before any approved change;
this observation is not a permanent rollback identity.

The existing secret-input file is:

**`/home/ubuntu/supabase/docker/.env`**, observed mode **600**, owner **ubuntu**.

Its contents were not read. The running Business API has no Lark environment
fields, no `LARK_APP_SECRET` field and no existing Lark secret-file reference.
The old assistant's Lark-side grants cannot supply a backend credential.

The owner must privately verify/inject the **old app's `LARK_APP_SECRET`** into
this existing protected server environment, or its already-operated secret
injector that supplies that field. Reuse an existing stored value/reference if
present; the file contents were not inspected. It is required for backend authorization-code exchange
and Tenant-token acquisition. Do not send it in chat, put it in source/JSON,
pass it as a command argument, print it with `docker inspect`/`compose config`,
or take it from browser/desktop storage. No new secret or app is needed, and no
credential should be rotated as part of this wiring.

The optional [Compose overlay](../business_api/docker-compose.lark-alphax.override.yml)
passes that external field only to `business_api`. It does not build/select an
image, change workers, add ports or change the existing route. It records the
verified public IDs, existing org, exact callback candidate and empty User scopes.
It sets production mode for the existing persistent-component checks and keeps
`BUSINESS_API_LARK_LOGIN_ENABLED` **0 by default**. The current production
container has no explicit `BUSINESS_API_ENVIRONMENT`; verify the production-mode
PostgreSQL, session, account-security and import-lifecycle checks in the candidate
rehearsal rather than silently retaining development mode.

## Pre-deployment sequence, for separate approval

1. Review the explicit dynamic organization-scope policy, the immutable candidate and the
   full retained Compose chain. Keep server and desktop Lark flags off.
2. Use [read-only SQL](../scripts/sql/lark_login_readonly_preflight.sql) through the
   existing private database connection. SQL exit zero is diagnostic only. Live
   inspection found all three 087 tables and both helper functions **absent**.
   Rehearse migration 087 and runtime-role ACLs on an isolated clone with the
   qualified image, then apply only through the approved migration process.
   The retained legacy release profile stops at 086; do not claim it installs 087.
3. The owner privately supplies `LARK_APP_SECRET` at the destination above.
   Validate Compose using `config --quiet`; never emit the expanded configuration
   or container environment. Verify only non-secret keys and field-presence flags.
4. Append the reviewed overlay after the qualified candidate-image override in
   the existing chain. Missing/mixed scope configuration must block enablement.
   Deploy/recreate only through the separately approved release procedure; no
   production restart or migration has been performed by this task.
5. With credentials, schema, ACLs and project configuration accepted, a separately
   approved server-flag enablement makes the real callback route available. Keep
   the desktop entry off while probing the callback without a version header and
   without OAuth state/code. It must reach the static sanitized Lark rejection
   page with no-store/referrer/CSP headers, rather than 426/404 or a login token.
   Also verify old login and production readiness.
6. Only after that live reachability acceptance, register exactly
   **`https://api.costflowx.com/business-api/auth/lark/callback`** in the existing
   app, preserving every original entry/event connection. It combines the real
   public client base `/business-api` with `GET /auth/lark/callback`, which Kong
   strips to the application path. The prior public probe returned426; no callback
   has been registered or claimed working. Complete real company employee OAuth,
   editor/nonmember/disabled employee checks and rollback acceptance before the
   desktop entry is enabled. No additional User OAuth scope is requested.

## Rollback

Disable the desktop entry and set the server Lark flag to0 through the approved
configuration procedure; this denies opaque Lark credentials while old login
remains. Restore the verified previous image and ordered Compose chain if the
candidate itself must be rolled back. Retain migration087 tables, identity/session
records and the existing shared data; do not drop tables, unlink old accounts or
restore a database snapshot over accepted later writes.

Flag-off is not durable remote revocation: an unexpired Lark session can resume
after re-enablement. If rollback requires permanent invalidation, explicitly
approve revocation of those Lark sessions using the existing session contract.
Do not revoke every password account or clear revocations to make smoke tests pass.
Keep the original assistant scopes, Bot, published availability and long connection;
the CostFlow software rollback does not require undoing Lark-side publication.
