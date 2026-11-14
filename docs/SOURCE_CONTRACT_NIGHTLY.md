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

Migration 093 supplies the three persistence tables already referenced by the
source scheduler: configurations, source heads, and run/claim slots. Earlier
source code contained the queries but no corresponding migration in this
checkout. This migration creates no rows. Configuration defaults are disabled,
and runtime access has local-organization RLS and no DELETE privilege. An
unknown pre-existing table causes migration failure for review rather than
being replaced or silently treated as compatible. Deployment must separately
verify any existing server schema before applying it.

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
source-bound contract rules. Changed imports conservatively enqueue the existing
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

The retained production Compose snippet does not inject these runtime flags. A
reviewed deployment overlay must explicitly supply them, the existing Lark
reader identity, and the current-identity reader URL/token-file wiring. This
candidate does not create credentials or change their persistent scope. The
retained `current_user_by_id` transport and Admin reader are vendor-only. The
app now fails startup with `source_contract_identity_scope_unwired` if SFH is
requested without an auth backend whose explicit current-identity source
contract includes `sfh_contracts`. The retained Supabase backend advertises only
`vendor_master`; toggling environment flags cannot widen it. Default-off ordinary
imports remain available. Test-owned identity resolvers are not production proof.

Before formal activation, verify the existing reader's originally approved
purpose, local-organization scope, configured-user set, and five returned identity
fields. If that authorization already covers SFH, implement and verify an explicit
SFH-capable adapter for that approved existing reader. If it does not, obtain
separate approval for the exact persistent read purpose and scope before changing
an endpoint allowlist, credential, or mount. Specify the service, fields/users,
storage and revocation method; never pass the Admin service-role credential into
the Business API. This candidate performs none of those access changes.
