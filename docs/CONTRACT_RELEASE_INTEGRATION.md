# Contract release integration preparation

This is local preparation, not a frozen release candidate or deployment receipt.
The base is b74dc299dcf5b2a151f0ca54ccd70ac8385e78ea. Contract source is frozen
ece86f8060d818184f80dfb79c59bff59385e28a; comparison base is
36f55ef607eb120d8b7337203f5581efa480f212. Neither source worktree is edited.

## Implemented preparation boundary

The exact 091 and 092 SQL bytes are retained with pinned canonical checksums.
`business_api/source_contract_schema.py` supplies read-only schema probes,
immutable-trigger body verification, complete ledger comparison, and a shared
async readiness probe. `phase9_business_api_deploy._source_contract_preparation`
binds those checks and exact migration identity without a version argument.
Its result always says `ready=false` and `release_authorized=false`. The subsequent isolated executor and candidate readiness wiring are described below;
production admission and scheduler activation remain unavailable.

The existing shadow default remains 013–086 plus 090. The preparation function
rejects expansion of that admitted baseline list rather than inheriting 093.
An additional 093 file in the source directory is filtered by the existing
shadow catalog and is neither selected nor executed by this preparation. Baseline
ledger comparison requires every expected entry, no unknown/duplicate entry,
and exact filename/checksum. A production ledger that differs, including a
historically compatible checksum, must be reconciled against actual accepted
evidence before qualification; it must not be rewritten to satisfy this check.

091 persists allocation evidence. 092 persists the guarded replacement journal.
Both are additive; rollback preparation retains their schema and requires the
actual recovery image to be tested against it. Synthetic readbacks cannot mark
rollback qualified. No destructive down migration is generated.

## Actual single release entry

Desktop release identity is distinct from the legacy server migration-chain
identity. The old server `_migration_contracts` whitelist (including 2.4.6)
must not be extended merely by putting a desktop version in it.

The operated `image_only_controller` calls `single_lock_release.locked_release`.
Its production plan explicitly requires `migration_free=true`; its transaction
drains, replaces, verifies and recovers images, and does not call the legacy
migration executor. The new preparation cannot enter that controller. A later
reviewed extension must add the fixed contract migration operation under the
same owner, preserve prewrite/review/source/image bindings, define pre/post
migration failure recovery, and bind all changed operational modules. Do not
turn `migration_free` off without that implementation and real qualification.

The signed-build manifest now binds fixed 091/092 identities and a separate
contract server profile. Candidate production /ready calls the contract guard
on the existing runtime cursor. Actual ASGI positive/negative routing and the
isolated runtime schema were verified separately. This does not qualify a
production deployment: controller migration admission and recovery compatibility
remain outstanding. Product version metadata has not been assigned a new release.

## Hunk selection rules

All ranges below refer to old-side line numbers in the common 36f baseline.
They identify candidate hunks, not permission to copy whole mixed files.

- `app.py`: select recovery route at 3480 and Proposal route within the 3483
  hunk. Preserve the original-form handler if retaining ordinary verification.
  Exclude scheduler flag expansion at 1376 and runtime installation at 3681;
  exclude Payment capture-file special cases at 3501 and 3537. Keep b74's
  compact receipt at 52/2420.
- `models.py`: source response fields at 400 support ordinary original-form
  continuation; keep b74's compact request at 154.
- `cloud_authority.py`: contract import at 36 and pending display/explicit edit
  hunks at 7914/7933/8181; retain all b74 projection/repaint hunks.
- `main_window.py`: contract matching/pending hunks at 3144–3220; retain b74
  Qt-deleted-wrapper shutdown protection at 776–786.
- `business_api_client.py`: Proposal resolver at 188; retain owner TLS cache.
- `grid.py`: pending choice/import hunks at 31/1302/1899/1944; retain b74
  outline/hidden-row optimization at 2725/3479–3489.
- `i18n_strings.py`: new contract/original-form strings at 4378; retain search
  cancellation text at 4754.
- `prepare_ci_postgres.py`: consider 091 seed tracking at 72 only together
  with the matching seed changes; retain b74 budget fixture and isolation checks.
- `file_imports`, `secure_file_imports`, `postgres_repository`, `source_refresh`
  and `original_form_refresh` are mixed and require function-level integration.
  Preserve session-bound ordinary imports and evidence refresh. Remove only the
  new scheduled capability branches, not their ordinary transaction guards.
  In particular, `import_source` currently imports `scheduled_receipt_authority`
  and later `queue_original_form_followup`; dropping scheduler modules alone
  would leave runtime import dependencies.

There is no overlapping edited line range in the eight shared non-document
files above. This is not proof that an actual merge or semantic integration
passes. Generated DEVELOPMENT section 8 and SYMBOLS overlap and must be generated
once after final costflow code shape, not copied from either candidate.

## Transplanted ordinary product closure, reviewed locally

1. SFH mapper and contract_source_records/allocation/dedup, manual_migration,
   override_state, cost_shares, matching/index/display.
2. Native file import, source_contract_import/rebuild/recovery/router; complete
   official capture revalidation, permission/session/fence and journal atomicity.
3. Persisted FLOW and financial projection, source-bound allocations,
   canonical_cost_facts, authority/vendor/compute jobs, project publication and
   transport, read models and scoped input revisions.
4. Manual allocation invalidation, financial edits, history/undo and dispatcher;
   pending original IDs must not remain effective cost-eligible IDs.
5. Existing UI pending warnings, explicit clears/same-ID reselection and
   Proposal resolution worker/session boundary; retain b74 shutdown/TLS/cache/
   compact receipt/OCC-SSE behavior.
6. Original-form evidence core and ordinary refresh/continuation: Payment
   supplier approval, Speed currency proof, input status/summary, source detail
   mapping, evidence retention, whitelist/projector and packaging. These are
   real contract dependencies and must not be confused with nightly activation.

Exclude the extra Payment capture-file import interface, scheduler 093 and new
nightly capabilities, and local archive lifecycle/external-sort tools. Do not
alter the frozen legacy transformer. The archive capture/verify and business
terminal results may be reused only with documented unchanged inputs and
relevant branches; no repeated 626-job rehearsal is implied by this preparation.

## Remaining qualification

Synthetic tests validate fail-closed preparation, not PostgreSQL parser/catalog
equivalence, live privileges, image compatibility, migration execution or API
startup. These require the separately authorized focused real environment after
the final integrated code exists. Run no full gate until that final shape is
ready; all source/image/evidence bindings must refer to that new candidate.

The isolated PG15.8 fixture subsequently exercised the fixed 091/092 schema.
Its original run retains 11 passed/one CRLF comparison failure, not a rewritten
green report. After canonical CRLF handling was fixed, a separately authorized
same-instance continuation recorded 13 explicitly attributed passing checks and
full per-case readbacks against helper SHA-256
`0e1052a37ab050e6ed951ec4252c6c947bff04c857b66b9e697f43677dbefcfa`.
It did not reapply migrations or recreate the database, and ended stopped.
The later exact one-user-trigger inventory check is a separate static tightening:
the 13-check result must not be represented as real-PG coverage of that addition.
None of these fixture results qualifies the business candidate or recovery image.

The journal's direct safety closure also rejects rewrite rules, additional user
triggers, table/column grants outside its actual owner and runtime role, and
runtime grant options or privileges beyond SELECT/INSERT/UPDATE. Owner identity
comes from the catalog, not a guessed role name. The runtime RLS check evaluates
`row_security_active` as the actual `costflow_business` current role. The shared
probe never switches roles; the isolated test explicitly uses SET LOCAL ROLE
and records both current_user and session_user. Maintenance-role readbacks must
not be presented as runtime RLS evidence.

Migration 014 revokes defaults for anon/authenticated for its current creator,
not every creator or role. Fixed 092 revokes PUBLIC and runtime DELETE but does
not revoke arbitrary existing/default grants. The archive schema profile
explicitly makes no owner/ACL assertion. Therefore these source facts cannot
prove that production defaults produce the expected journal ACL. Any extra
grant discovered there blocks qualification for review; this preparation never
revokes it or changes pinned 092 to manufacture a passing result.

Existing archived schema text (SHA-256
`3f20786de76eb74e6b0e771c21a88b250b8365c6d94a4aa0cbb949c2ca135e5e`)
records postgres/public default TABLE ALL grants to anon, authenticated and
service_role, and supabase_admin/public defaults to postgres and service_role.
If the actual creation identity and current defaults match that historical
state, unchanged 092 retains these grants and the strict journal ACL guard
rejects them. This is conditional historical evidence, not a current production
exposure finding. Current session identity, creator/default ACL and inherited
membership must be read back before selecting a migration remedy. Changing 092
or adding a permission migration requires separate review and new identities.

The first unified journal-closure fixture batch failed at its initial positive
readback: aclexplode rejected an empty zero-dimensional aclitem array introduced
by the new column-ACL probe. No negative cases ran. The same owned container was
stopped and retained; the failure evidence remains unchanged. The narrow repair
passes absent/empty column ACLs as NULL to aclexplode while still evaluating all
table grants and nonempty column grants. Its real-PG qualification is separate
from the earlier 13 attributed checks.

After independent static review, the same stopped fixture ran one corrected
batch with helper SHA-256
`85d45913e3ba06ca646354f259a87538651ef97645ed4d56672c43f5447919db`
and PostgreSQL test SHA-256
`a087d8dd653d3de62feef3ad610d1f1d30fbceb97a86e9f3b5ab0ab09315fba0`.
All ten test groups passed: NULL/empty/normal ACL inputs and runtime/maintenance
identity, six direct journal-closure cases, and three earlier cases whose
expected failed predicates changed (RLS, DELETE and PUBLIC). The batch lasted
4.08 seconds and did not reapply migrations or rerun the other earlier cases.
Each negative case was rolled back. A final positive readback passed. Independent
inspection confirmed the original container exited successfully, without OOM,
at 2026-11-11T20:32:22.777237363Z and remains retained. Extra trigger/rule tests
prove catalog rejection, not execution of an exploit. Historical defaults and
real recovery compatibility remain unqualified.


## Subsequent qualification, 2026-11-12

The authorized r1 production read-only packet established current creator and
public default grants. No journal existed. With explicit approval, unpublished
092 now revokes ALL only on its new journal from anon, authenticated and
service_role. Global defaults and other tables are unchanged. Its new SHA-256 is
fd44a76cc0ecb66a337218289fd5b42121ad9dfd9afc8276d7a9f5bfefb89d72.
The complete 75-row existing ledger is pinned only after the repository's
existing per-migration compatible-checksum validation; no ledger is rewritten.

After retained failed attempts, cont2 passed the actual isolated executor path
in 20.666 seconds. It reused the verified old-092 ACL rejection/rollback proof,
checked the exact retained empty fixture and ledger, rejected a same-wrong-DB
connection pair, and applied the new fixed 091/092 pair once. The ledger then
contained 77 rows; all 19 actual runtime schema checks and trigger body passed.
Creator default ACLs were unchanged. Both containers exited zero without OOM
and were independently confirmed stopped at 02:18:07 UTC. Objects are retained.
The address query now uses host(inet_server_addr()) because PostgreSQL's explicit
inet-to-text cast includes a netmask. Other target equality checks remain.

This qualifies the synthetic schema/executor path, not production deployment,
ordinary contract API/UI behavior, the full product gate or old-image recovery.
Production admission remains fail-closed. No migration 093 is admitted. The old
production image-only migration_free protection remains unchanged. The desktop
version is still preparation metadata, not a contract release identity.
Before production execution: validate the affected service candidate and its
immutable image, qualify old-image compatibility/recovery with the added schema,
finish the original controller's explicit migration admission and release
identity/manifest/readiness binding, disclose migration impact, and obtain the
required formal approval. No production migration was performed.

### Local production-profile adapter (not yet production-qualified)

The controller now has an explicit `contract-091092` operation separate from
legacy `deployment` / `migration_free=true`. The original single-lock entry
installs the fixed pair after its `before_switch` refresh. Qualification binds
exact candidate/recovery sources, archives, operational modules, SQL checksums,
DB daemon/container/network/system identity, and actual retained-schema recovery
compatibility. Hashes bind reviewed facts; they are not new user permission.

After drain, the maintenance transaction locks the existing rebuild snapshot
tables in SHARE mode, compares the latest scoped business snapshot, and applies
only the pinned pair. No business edit is overwritten by that schema step. The
later replacement must still use its own latest OCC/manual protection. New API
readiness precedes a confirmed business transition; only then may the new worker
start. Unknown SQL/business outcomes require readback, never replay or automatic
old-worker restoration. Both existing sessions close under the original owner.

This is local code and synthetic wiring coverage, not a production run. The CLI
still refuses a contract deployment without an explicitly supplied existing
maintenance/runtime session provider and current-edit-safe business-transition
adapter. Those concrete transports, immutable candidate images, actual old-image
compatibility, and the real business acceptance/readback remain unqualified.
No admission record or qualification result has been manufactured. The original
backup scope remains backup evidence, not migration permission. Unchanged
091/092 SQL qualification from cont2 is reusable; the new production-only fence,
transport and recovery paths require their own targeted qualification.
After business replacement begins, schema-only compatibility cannot authorize
restoring old workers. This implementation deliberately keeps that recovery
branch closed, including a confirmed business callback followed by later failure;
post-rebuild old-rule compatibility has not been qualified. Business callbacks
are attempted once and an unknown result is never replayed.

### Existing-container session provider, local implementation

The later provider delta supplies the concrete session callback from the same
controller builder; callers cannot silently omit it and get a no-op. It uses two
bounded psql processes in the existing pinned DB container, so API drain cannot
kill either session. The original postgres Unix-socket identity and the runtime
DSN's configured DNS / actual server IP / session role / SSL state are separate
contracts. The existing runtime credential travels only in private process stdin
for that same account/database; never argv, evidence, source or a credential file.
Unsupported certificate-file/indirect libpq settings fail closed rather than
being discarded. No new container, network, role, grant or SET ROLE is involved.

A missing response poisons the session and prevents replay. Reconciliation may
open only a fresh READ ONLY channel; it must first prove that the original
backend PID plus start time is gone. Before this readback, the local sender must
be stopped and all pending writer threads joined; an idle backend is not proof
that queued SQL cannot still arrive. Observing a
baseline while that writer is active is not rollback proof. Both the fresh
reader and original sessions remain owned for bounded close and explicit unknown
outcome reporting. Queries, pipe writes, response reads and handshakes share the
release deadline; failed cleanup remains a failure, not a stopped claim.

The original-channel capability read on 2026-11-12 at 03:32 UTC passed (no writes):
maintenance socket, runtime DNS `db` to `172.18.0.2:5432`, postgres database,
costflow_business role, Python 3.13.15 / psycopg 3.2.3, SSL false, both transactions
read-only and rolled back, pinned containers unchanged. That receipt does NOT
qualify moving the runtime client into the DB container or the new psql protocol.
The corrected runtime provider passed the separately reviewed r9 READ ONLY
validation at 04:37 UTC on 2026-11-12: same role/database/server, JIT off, SSL
false with original effective sslmode prefer, rollback status zero, explicit
close and independent exact PID/start disappearance. Receipt stdout SHA256:
33551b5e8fa9bcdd557bd718274fc033adfac007b4c72763199f523c7ff306f7.
The earlier r5 maintenance session was separately confirmed absent; its runtime
failure and r2 input failure are retained. This is not write or complete
release qualification. The business-transition callback,
actual image/compatibility evidence and production execution remain pending.


Provider transport correction (2026-11-12): PostgreSQL REL_15_8 psql
startup.c lines 243-253 passes the explicit dbname option to PQconnectdbParams.
libpq fe-connect.c lines 5474-5494 expands explicit dbname connection strings,
then lines 5594-5603 adds defaults; environment fallback at lines 5641-5651 is
copied literally, not URI-expanded. Therefore the earlier full URI in PGDATABASE
was an invalid transport design. The recorded runtime failure did not retain
raw stderr; this source finding does not establish its exact server log contents.
Sources: https://github.com/postgres/postgres/blob/REL_15_8/src/bin/psql/startup.c
and https://github.com/postgres/postgres/blob/REL_15_8/src/interfaces/libpq/fe-connect.c.
The corrected transport sends separate host, port, bare database name, user,
password, SSL mode, exact reviewed PGOPTIONS and bounded connect timeout through
private stdin into fixed shell variables. No URI or credential enters argv or
files. Unsupported URI options, duplicate options and decoded line delimiters
are rejected rather than silently discarded. PGOPTIONS is restricted to empty
or the exact observed bytes `-c jit=off`; actual runtime JIT must also read off.

## Authentication while the gateway is drained

The optional `BUSINESS_API_GOTRUE_INTERNAL_URL` selects the existing GoTrue
service's direct origin for online authentication. An empty value retains the
original `SUPABASE_URL/auth/v1` route. This candidate does not set the option in
production or change the compose network. The direct target must first be
verified against the existing authentication container, DNS, port and network,
then bound in the reviewed deployment configuration. Request input cannot select
this URL. Userinfo, paths, query strings and fragments are rejected; HTTP
redirects are not followed. Existing user/role/organization and session checks
remain in place. Neither local JWT parsing nor starting the public gateway early
is an acceptable substitute for the live identity check.

This configuration alone is not controller qualification: the one-time current
session transport, normal import/confirm and exact receipt-job continuation,
and real terminal readback must still be connected and rehearsed. No production
identity, deployment or business-transition success is claimed by these tests.

## Subsequent default-off SFH schedule candidate

The source-only SFH schedule follow-up supersedes the scheduler exclusions above
only for `sfh_contracts`. It restores the dedicated current-actor capability,
upsert adapter, durable source claims and exact receipt compute continuation.
Ordinary contract confirmation/session/lease and lost-ack safeguards stay intact.
Payment/Speed runtime and capture-file exclusions remain unchanged.

093 is a separate source candidate with an explicit disposable
`093_source_schedule` test profile. Its presence does not extend the production
091/092 profile, controller migration admission, or enable a clock. Startup of
the opt-in worker requires positive read-only 093 schema/ACL evidence under the
restricted runtime role. See [SFH operating boundary](SOURCE_CONTRACT_NIGHTLY.md).

The one-time user-authorized ledger rebuild does not convert into a repeated
clear/rebuild schedule: future updates are upserts. New source contracts use the
shared new rules; flow manual amounts/projects/codes and future manual contract
choices retain their ordinary protections.

## Frozen reader packaged with the desktop

The desktop includes the original read modules under `components/contract_reader`.
Using the project's Python environment, run
`python components/contract_reader/unpack.py <new-directory>` from a source
checkout. In the Windows one-folder installation the same files are under
`_internal/components/contract_reader`. The destination must be new. The
command verifies the archive and the extracted files, then starts an isolated
Python process to verify the original source-tree and export-client hashes and
compile the reviewed query catalog. It requires no network or database login.

Use that extracted root for original-reader processes. The current desktop
continues to use its own modules. Production read sessions still require the
existing qualified owner, read-only transaction and bound receipt.
