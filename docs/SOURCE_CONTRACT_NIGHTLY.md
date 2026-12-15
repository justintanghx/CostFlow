# Default-off SFH source updates

This is a source candidate and an operating contract, not evidence that a
production schedule is enabled. It covers SFH contracts only. ADU contracts are
not wired by this entry. Payment/Speed scheduled original-form continuation and
the general FLOW API source-row writer remain excluded from this candidate.

## Existing authority and persistence

The entry reuses `ApiSourceNightlySchedule`, `ApiSourceNightlyWorker`,
`SecureImportService`, `file_import_runs`, `business_mutations`, and the existing
compute queue. It creates no account, token, role alias, synthetic session,
operating-system task, or independent scheduling framework.

Migration 093 creates missing scheduler storage on a fresh database. On the reviewed
legacy installation it locks the three shared tables and verifies the complete
set against the PostgreSQL 15 catalog fingerprint before upgrading them in place.
A partial or changed set, unfinished slots, or incompatible stored values abort
the transaction. The existing project and vendor configuration revisions, run
identities, source receipts, and nullable historical actor/session fields survive.
PostgreSQL enforces presence of those two fields on subsequent writes. The
migration grants the business role SELECT, INSERT and UPDATE under local-organization
RLS and revokes the three platform roles' previous table grants. Check readiness
as the real runtime role. Enabling SFH requires its own current administrator
configuration after migration.

The app is off unless `BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED=1` and the
existing API-sync, source-nightly, and atomic-publication gates are all enabled.
Those flags only install the entry. They do not grant contract-write authority.

## Explicit product configuration

The authenticated configuration route is
`PUT /api-sources/sfh-contracts/nightly`. Its request requires `enabled`,
`time_zone`, `local_time`, `expected_config_revision`,
`import_protocol="costflow.source-contract-import.v1"`, and `mode="upsert"`.
It uses the existing current-user authentication, active actor-session header,
global administrator requirement and contract-import permission. The existing
identity backend resolves that administrator again at configuration and on
each background authorization check.

The configuration audit binds the registered SFH target and registration hash,
the dedicated `source-config-contract-import-v1` capability, upsert mode,
import type, and permitted compute-job types. Old master-only or generic source
configuration audits lack this capability and cannot authorize SFH writes.

The same prefix provides authenticated `GET` status, `POST /runs` with a
client-generated request UUID, and `GET /runs/{request_id}`. An existing UUID
returns its original durable run. New run requests do not create new authority.
Status separates source publication from remaining compute work and exposes a
blocked worker instead of reporting a successful refresh.

## One complete capture and atomic result

The collector reads the full registered SFH table through the official reader.
The original parser checks target, complete paging, counts, duplicate identities,
field IDs/types and USD proof. No navigation view, filter, partial page, mapping
callback, or uploaded trust marker selects the writer's scope.

The original durable importer retains immutable bytes and parser fingerprints.
Business preparation reads current masters outside the write fence. The official
table is then reread, and the locked writer checks source/schema/master/packet
hashes again. A structured scheduled-import context must match the real schedule,
repository, current backend actor, configuration, source claim, owned applying
import run, apply lease, exact request, and parsed data. It is not an allow flag.
Ordinary imports without a real session still fail; scheduled authorization is
limited to this dedicated upsert path.

Ledger upserts, business audit, queued jobs, durable import success, and the
source publication receipt commit in the same transaction. A lost response is
resolved by reading that same run and receipt. An unresolved apply is not
re-exported under a fresh identity; it blocks for explicit recovery. The existing
vendor-only expired-apply recovery is not broadened to contracts.

Missing source rows do not clear the ledger. Repeated equal imports preserve
identity and enqueue no new work. New or changed source records use the shared
source-bound contract rules. An upsert that conflicts with protected contract
fields, physical lines, or manual payment assignments keeps the effective
contract and records the incoming source packet and review reasons. The ledger
exposes the reasons to authorized readers. A previously unawarded source record
requires review before gaining award eligibility. Recording the same review
again leaves the revision and compute queue unchanged.

Changed imports conservatively enqueue the existing
bounded FLOW/vendor and project financial jobs, including previously unmatched
flows. This candidate does not yet narrow that scan to only changed
project/vendor combinations. Field-level manual values and explicit clears are
protected by the existing projection code.

Scheduled jobs carry a restrictive source/run/import binding. The ordinary
queue drain and unguarded direct-ID consumers leave them unclaimed; the
dedicated exact-run consumer is required. Human import jobs are unchanged.

The receipt consumer runs only its original job IDs and repeats real current
backend authorization before claiming, after claiming, under the original
business fences, and immediately before committing outputs and success events.
Deferred preparation repeats authorization after its read transaction is rolled
back and publication locks are acquired. A rejection rolls back that attempt's
business output; the retained import receipt is not relabelled or reimported.
The ordinary compute worker retains its original claim, cancellation and input
version checks. The additional exact-run guard does not grant access or bypass
any of those checks.

## Acceptance and rollout boundary

Offline tests cover default-off behavior, dedicated capabilities, old-config
rejection, current-actor revocation, expired/stale claims, immutable previews,
and refusal of arbitrary authorization/publication callbacks. The isolated
PostgreSQL tests exercise the original persistence and transaction path with an
explicit official-reader test double, not a live API connection.

Before enabling production, the exact candidate still requires the final gate,
reviewed migration and rollback readiness, an explicitly approved real current
administrator configuration, complete live API capture, same-run receipt
readback, queued-job completion, and independent client/output convergence.
Neither migration nor test success is permission to enable a production clock.

## Deployment prerequisites are not test substitutes

The production configuration remains unchanged. In a separately approved
rollout, enable `BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED` and the three
existing Lark gates listed above only after checking migration 093 readiness.
The existing Lark source reader keeps its own authorization.

Bind one existing `local` administrator to the dedicated current-identity route
`/internal/source-identities/sfh/current` on Admin. Set
`SOURCE_IDENTITY_SFH_ACTOR_ID` and `SOURCE_IDENTITY_SFH_TOKEN_SHA256` on the
Admin service and the same actor ID through `BUSINESS_API_SFH_IDENTITY_ACTOR_ID`
on the Business API. The Business API also needs the dedicated HTTPS
`BUSINESS_API_SFH_IDENTITY_READ_URL`, exact `BUSINESS_API_SFH_IDENTITY_PEER_ORIGIN`
and `BUSINESS_API_SFH_IDENTITY_READ_TOKEN_FILE` (a distinct read-only credential
file). The existing vendor identity endpoint, credential and permissions stay
unchanged. The Admin service-role credential must never be passed to Business
API. None of these settings is provisioned by this change.

The identity contract is read-only and returns only user ID, role,
organization, project IDs, and force-password-change status for the one named
actor. The actor must then configure the schedule through the authenticated
product route with an active session and current contract-import permission.
The ordinary identity reader treats an absent organization attribute on a
legacy native account as `local`. The scheduled reader requires an explicit
organization from the identity provider. Before activation, compare the same
account across both readers. An unavailable scheduled reader is a configuration
failure and leaves the ordinary import permission in effect.

The Admin companion preserves the incumbent seven-day session lifetime check
when adding the SFH current-identity route. The first contract replacement
can proceed through the ordinary entry with the SFH schedule disabled.
Before release, verify the real configured actor, a complete provider capture,
the same durable publication/run receipt, the queued financial terminal and
client readback. Synthetic PostgreSQL or HTTP tests are not that proof.
