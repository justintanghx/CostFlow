# Disposable real authentication/session rehearsal

The bounded synthetic four-container real auth/session gate **passed** on frozen
source `ca10994e25528e45bbb445a90d348669904fb891`, tree
`30cf3476d22c279d7766b6df459c879abc0cd6b8`: all15 checks, 9.652seconds, exit0,
with complete owned cleanup. The [passing archive](container-auth-qualified-20261002/README.md)
retains the exact source, images, manifest and rejection proof; the
[earlier archive](container-auth-20261002/README.md) preserves compatibility success
and the distinct failed full run. This is not production ten-container parity or
current Windows release qualification. Default plans and unresolved `--run` calls
still perform no image inspection, pulls or service startup.

## Immutable authority and explicit execution

`real-auth-images.json` records owner-observed GoTrue v2.189.0, Kong 3.9.1 and
PostgREST v14.12; vendor digests remain null. Cached ordinary PostgreSQL15.8 has
an exact digest/local image ID and observed150008 version, and is distinct from
owner-observed SupabasePG15.8.1.085. This checked-in template remains unresolved
and fail-closed. Actual ordinary-PG compatibility passed with a separately
approved exact-image/source manifest preserved in the earlier archive.
The adapter never substitutes a floating tag or .086 image and never pulls,
builds, installs dependencies or reads account/production credentials.

A coordinator-approved manifest outside Git must bind each required digest in
`approved_image_digests` and bind the exact reviewed runtime commit/tree in
`approved_runtime_source`; the retained lock-manifest SHA remains fixed. These
fields are unresolved in the checked-in template to avoid self-referential
commit pins. Readiness flags are descriptive placeholders: setting them true
cannot grant execution. The adapter independently reads the actual clean source,
locks/installed versions, locally cached image digests/IDs, Linux/amd64 platform,
container/network/configuration constraints and actual service readiness.

```sh
/workspace/CostFlow-Recovery-venv/bin/python -B scripts/real_auth_rehearsal.py
# Blocked template: exit2, no external actions:
/workspace/CostFlow-Recovery-venv/bin/python -B scripts/real_auth_rehearsal.py --run
```

Only after parent-directed legitimate registry recovery and separate review of
the resolved approved manifest, use a **fresh** evidence directory outside Git:

```sh
# Unverified compatibility: explicit probe approval must also be in the manifest.
python -B scripts/real_auth_rehearsal.py --run --compatibility-probe \
  --manifest /absolute/approved-manifest.json --output /absolute/fresh-probe-evidence
# After independent review of actual probe evidence, mark compatibility verified
# in a reviewed manifest; retain exact runtime-source/digest bindings.
python -B scripts/real_auth_rehearsal.py --run \
  --manifest /absolute/approved-manifest.json --output /absolute/fresh-auth-evidence
```

No registry requests or new execution are authorized by this adapter or these
examples. Historical retry windows and consumed manifests do not authorize
automatic retries or bypass account/route/quota limits.

## Actual bounded wiring

Four cached digest-bound containers share a uniquely labelled Docker **internal**
network: ordinary PG, GoTrue, PostgREST and Kong. Containers publish no host ports.
Two owned native TCP relays expose PG and the actual Kong container on pre-bound
random127.0.0.1 ports, forwarding raw bytes to independently verified numeric
internal endpoints. No HTTP/authentication rewriting or provider replacement is
introduced. Provider images must have no unexpected declared
volumes. Containers run nonroot, read-only, with all capabilities dropped,
no-new-privileges, no restart, disabled Docker logs,128 PIDs, one CPU,384MiB memory
(PG768MiB), equal swap ceiling and256 file descriptors. PGdata is512MiB tmpfs;
Kong runtime scratch is a64MiB tmpfs at `/var/run/costflow-kong`, configured by
`KONG_PREFIX`; generated configuration and temporary files are ephemeral. The
vendor `/usr/local/kong` tree stays visible on the read-only image root. No host
Docker socket mounts, privilege, persistent volumes or public ports are used.
The host Docker CLI uses its existing local socket; it is not exposed to containers.

The20:02 executor probe found a correctly requested127.0.0.1 PG binding but no
allocated host port across repeated running-container inspections through6.2762
seconds. This is an internal-network publication mismatch, not a brief startup
race: [Moby28.4 skips external connectivity programming for internal networks](https://github.com/moby/moby/blob/v28.4.0/libnetwork/endpoint.go#L661).
The original `create(publish=...)` still requires an actual allocated loopback
binding and rejects configured-only/empty/public bindings. The internal-stack
path explicitly creates unpublished containers and verifies the complete owned
container-ID set, images/labels/resource limits, internal bridge/IPAM identities,
endpoint IDs and private IPv4 addresses before starting relays. All configured
and realized publication is rejected on that path. No fallback, daemon/security
change, external network or0.0.0.0 host bind is used.

Each relay inherits its tracked pre-bound socket, clears the cancellation mask,
disables core dumps/output, and binds nonce/PID/create time/command/listener
ownership. It has one CPU affinity,90 CPU seconds,256MiB address space,64FDs,
eight active connections,3-second connect,30-second idle and60-second connection
limits. A connection expires after60seconds even while active; long-lived clients
must reconnect within this synthetic harness. No timeout counts as readiness or
protocol success. Destination ownership is rechecked before schema initialization,
provider readiness and shipping session assertions. Existing cleanup stops
relays/native APIs before containers, then positively proves PID/listener absence.
The failed executor probe's owned container/network/private-file cleanup passed;
providers were not reached. The fix's offline tests did not establish container acceptance. Subsequent
coordinated runs established compatibility at `453aa8d2` and full session
acceptance at `ca10994e`, with their distinct archived source/readback bindings.
The focused source/container/native contracts passed190 tests, including actual
raw-byte/half-close relay and PID/listener cleanup fixtures; those fixtures are
not provider doubles or runtime qualification. Independent code review found no
material blocker. Source-built native acceptance remains bound to its original
frozen source and receipts, not this later container transport change.

Business API and Admin run as owned native Uvicorn processes using the existing
locked Python3.13.7 environment. They inherit pre-bound127.0.0.1 sockets, single
workers,1GiB address-space/120CPU-second/256FD limits and one-core affinity. Their
environment is built from a small allowlist, not inherited production/proxy/DSN
settings. Business API uses the real SupabaseAuthBackend, database-backed session
and account-security stores, with active-session enforcement enabled.

Kong routes `/auth/v1/` to GoTrue and `/rest/v1/` to PostgREST, stripping prefixes
and requiring generated API keys. Missing/wrong-key rejection is checked. Shipping
Business/Admin use this gateway for provider and REST calls. Protocol probes use
separate loopback Business/Admin clients; their own routes are **not** proxied
through Kong. This bounded architecture does not qualify a production gateway,
TLS edge, Supavisor, Windows desktop, worker/performance or the full cloud chain.

Database initialization reuses `seed_database`/`baseline_declarations` from the
retained synthetic migration helper:060 fixture and retained baseline declarations,
then all numbered migrations through086. This is fresh synthetic initialization,
not rerunning the086 rollback/restore qualification or performance rehearsal.
The abbreviated fixture `cloud_sessions` table and its seeded rows are replaced
in this owned DB with `admin_service/schema.sql` and032 runtime ACLs **before**
provider users exist. The replacement is empty, UUID-based shipping session DDL.
GoTrue runs its own auth-schema migrations as the non-superuser schema owner.
PostgREST authenticator has NOINHERIT and only anon/authenticated/service_role
membership. An explicit **synthetic-only** session RLS policy permits the service
role without BYPASSRLS; it does not claim to reproduce production permissions.

Ephemeral passwords and HS256 JWT secret/anon/service keys are generated per run;
no caller-supplied DSNs/accounts are accepted. Private files are mode0600, except
read-only Kong config0444 inside a mode0700 task directory. No SMTP, external
OAuth, production data, global trust/policy/settings changes or purchases occur.
Vendor configuration references (synthetic choices, not production equivalence):
[GoTrue v2.189.0 README](https://github.com/supabase/auth/blob/v2.189.0/README.md),
[PostgREST14 configuration](https://docs.postgrest.org/en/v14/references/configuration.html),
[official Supabase Kong configuration](https://github.com/supabase/supabase/blob/master/docker/volumes/api/kong.yml).

## Protocol and evidence

### Optional synthetic restore and native API TLS continuation

`--synthetic-restore-tls` extends the existing full four-container rehearsal.
The actual frozen `aaee1dc22fb5d2e54a3e0d96ac00e22587470b0c` run passed all15
protocol checks in13.989seconds, exit0, including same-cluster restoration and
native API TLS readback. [Failed/passed originals](synthetic-restore-tls-20261002/README.md)
and their [eight-file hash index](synthetic-restore-tls-20261002/archive-integrity.json)
retain exact source/image/manifest bindings and complete cleanup. The earlier
`ca10994e` auth-only receipt retains its own narrower scope.
The command requires `--run`, excludes compatibility/diagnostic modes, and also
requires the exact boolean `synthetic_restore_tls_approved: true` in the separately
reviewed manifest. Keep the same qualified image digests/compatibility bindings;
replace `approved_runtime_source` with the new reviewed clean commit/tree and
retained lock SHA. No unresolved template, consumed approval or historical pin
authorizes another execution.

```sh
python -B scripts/real_auth_rehearsal.py --run --synthetic-restore-tls \
  --manifest /absolute/reviewed-synthetic-recovery-manifest.json \
  --output /absolute/fresh-synthetic-recovery-evidence
```

After the retained protocol establishes a real active session, the hook stops
both owned native APIs and provider containers, closes the old API listeners,
then takes private repeatable-read/read-only snapshots. It uses the exact owned
PG15.8 container's `pg_dump` to create a custom dump in its disposable tmpfs,
hash-binds those bytes, creates an empty `template0` database with a distinct OID,
and uses `pg_restore --exit-on-error` preserving owners/ACLs. It compares all
synthetic `auth`/`public` table rows, table/schema/function ownership and ACLs,
RLS policies, sequence state, database owner/ACL/settings, default privileges,
existing cluster roles/memberships and the retained migration schema/ledger.
Row contents and individual row hashes never enter the receipt. A failed
comparison can export only whole-table counts/SHA256 hashes for data.
Routing overrides, target collisions/nonempty state, changed dump bytes or
snapshot drift fail before activating the restored database.

The original database is retained under `costflow_before_restore`; the restored
database takes the original disposable name only after both comparisons and
absence of clients pass. Restarted GoTrue/PostgREST and new shipping Business/Admin
processes connect to the restored database. Generated one-day fixture certificates
are trusted only by individual clients. Actual provider user, REST/SQL session,
protected Business API and Admin heartbeat readback must pass; Business/Admin
support verified TLS1.2 and TLS1.3 and reject untrusted/wrong-host certificates,
plaintext and missing/invalid bearer authentication. All original15 main checks
remain, including logout, SQL revocation, revoked protected API and revoked
heartbeat, now completed against the restored database over native API TLS.
Independent final SQL requires the restored session revoked while the retained
source session stays active. The provider gateway and internal provider traffic
remain HTTP inside this bounded loopback/internal-network harness.

The existing300-second deadline, exact source/lock/image readback and owner cleanup
remain. The plan uses four existing cached images, four containers, six tracked
native processes/listeners including replaced APIs, one internal network, and
literal owned configuration/certificate files. A dump over24MiB, snapshot over8MiB,
over256 tables or over2000 rows per table fails closed. Cleanup removes the owned
PG container and both database copies plus dump tmpfs, and positively checks every
tracked PID/container/network/listener and private host file. Only sanitized text
receipts may be retained; no dump, key, certificate private material or binary
upload/cache is needed. No CI, pulls, installs or production access is implied.

This closes only a synthetic database restore on an existing owned cluster and
native Business/Admin loopback TLS. It does not restore cluster-global roles onto
a fresh server, prove production backup origin/coverage, execute the formal
BUSINESS application restore/rollback gate, reproduce production permissions,
qualify a persistent TLS deployment or production ten-container stack, or qualify
Windows signing/GUI/release. Those gates remain open.

The final focused native/container/restore/Windows contracts plus explicit existing
TLS transport fixtures passed636 tests in17.55seconds. The two retained JUnit
record-property warnings remain visible. The new owned Admin TLS fixture actually
negotiated both TLS versions, rejected certificate/plaintext failures and verified
PID/listener/private-file cleanup. SQL/Docker recovery contracts use doubles;
those earlier offline checks did not qualify runtime. Actual restore/provider/
session continuation is now qualified only by the separate `aaee1dc` receipt.

The first actual extension run on `07fff1ec` failed in13.85seconds, exit2,
at `recovery:restored_snapshot_mismatch`, after successful `pg_restore
--exit-on-error` and dump-hash verification. It failed before database activation,
provider restart or TLS. All four owned processes/containers/listeners, the
internal network and private files were absent after cleanup; both acceptance
flags stayed false. That receipt did not capture which snapshot field differed.
Physical column-number gaps from dropped GoTrue columns are an unproven hypothesis
for that observed failure, not a measured diagnosis.

Recovery now compares the ordinal order of surviving columns rather than physical
`attnum`. PostgreSQL retains dropped attributes physically while ignoring them
in SQL ([PG15 catalog reference](https://www.postgresql.org/docs/15/catalog-pg-attribute.html));
a logical dump/restore can therefore recreate equal visible columns at different
physical numbers. The recovery query replaces only the column-position expression
in the retained schema contract with `row_number()` partitioned by relation and
ordered by positive, nondropped `attnum`. Every other schema expression and the
full migration ledger remains exact. Column order/type/default/nullability/identity/
generation/ACLs, constraints/indexes/functions/triggers/policies, roles, sequences,
all rows and the other metadata remain required to match. The original migration
guard module and its physical-position assertions are byte-for-byte unchanged.

If another comparison fails, `snapshot_mismatch` in the final failed receipt
identifies differing components, catalog objects and fixed changed-field names;
column-order mismatches include numeric ordinals. Data differences contain only
whole-table row counts/hashes. Definitions, ACL/config contents, signatures, row
values and credentials are omitted; unsafe or secret-looking names are redacted.
It retains at most64 structural/data examples plus a separate maximum64 physical
column-number examples, with total counts/truncation flags. Physical numbers are
diagnostic only, and appear on a successful logical comparison too. This evidence
is attached after owner cleanup and never changes failure/acceptance flags. The
actual `aaee1dc` run subsequently matched143 auth/public tables,160 rows and74
ledger entries with all strict logical/security metadata preserved. Its443,147-byte
custom dump was hash-verified. Fifteen physical-number differences in
`auth.oauth_clients` and `auth.saml_relay_states` were recorded as diagnostics;
they do not retroactively identify the unrecorded cause of the `07fff1ec` failure.
Provider/REST/SQL user/session readback, native Business/Admin TLS1.2/1.3,
certificate/plaintext/bearer negatives, logout/revocation and original-source
session isolation passed. Both runtime acceptance flags are true; nested protocol
acceptance remains false because it does not own qualification. Cleanup positively
proved six PIDs/listeners, four containers, one network and private files absent.
Fresh-cluster recovery and full cloud acceptance remain open.

Final logical-snapshot validation passed711 focused tests in18.16seconds, including
the retained migration/rollback contracts and explicit TLS fixtures. Ruff, syntax
and all82 historical/container archive hash bindings passed. The two existing
JUnit record-property warnings remain visible. No real restore rerun or CI was
performed by this source change.

Frozen `9ff1474a` archive integration repeated711 focused tests in19.70seconds, with Ruff and
all90 historical/container/recovery archive hash bindings passing. Runtime code
and original receipt/index bytes remain identical to the reviewed source/archive;
only current status, this runbook and the next bounded plan were updated. No CI or
runtime was rerun by this integration.

### Fresh synthetic cluster reconstruction

Fresh-cluster reconstruction is feasible in this synthetic scope without
production credentials or additional external privileges. The separate
`cloud/synthetic-fresh-cluster-20261002` source implements the explicit opt-in path,
but is **not runtime accepted** until a separately authorized frozen run passes.
Same-cluster restoration does not reconstruct
cluster-global roles; PostgreSQL documents that those are separate from a database
dump ([PG15 globals reference](https://www.postgresql.org/docs/15/app-pg-dumpall.html)).
No quick-server-migration claim follows from the measured13.989second same-cluster run.

The extension reuses a second `OwnedStack` and the same four
exact cached image profiles on its own uniquely labelled internal network. This
avoids changing container alias/identity or network-membership guards in the
qualified source stack. The source and target each need explicit journalled
ownership; target cleanup must run first and source cleanup must still run after
any target failure. The bounded plan has eight containers, two networks, eight
tracked native process/listener handles and two tracked, short binary-transfer
children, using the existing per-service limits. Preflight requires at least4GiB
effective free memory (minimum of host and readable cgroup/ancestor headroom),
1GiB free temporary storage and at least128 file descriptors with32 available.
Unreadable/misbound controls, a subtree/private v2 namespace hiding memory
ancestors, unsupported v1 memory hierarchies, or insufficient resources fail before owner mutation; the guard never
changes namespace/daemon settings to make a run possible.
The single300second overall bound reserves120seconds for cleanup and permits at
most180seconds of work; an earlier caller alarm shortens those bounds and is
restored with elapsed time deducted. Fresh-mode Docker commands are capped at
10seconds during work and2seconds during cleanup. The source implementation
does not acquire images or activate CI. A real executor resource readback is
required before owner mutation.

1. Quiesce source writers, retain the active session, capture the private snapshot
   and hash-bound database dump, and read-only capture its PG system identifier.
2. Reject any globals beyond the declared synthetic contract before reconstruction:
   `postgres` plus the six fixture roles (`costflow_business`, `supabase_auth_admin`,
   `authenticator`, `anon`, `authenticated`, `service_role`), pinned-image builtin
   roles, the three retained authenticator memberships, declared role settings,
   builtin tablespaces and expected parameter privileges. Connection limits,
   validity, membership grantors and builtin database owner/ACL/access flags are
   explicit too. Unknown roles, grants,
   tablespaces, replication or unreviewed settings fail closed. Recreate permitted
   role attributes/memberships/settings with typed SQL; use the already generated
   in-memory synthetic passwords, never read/copy password hashes or replay an
   arbitrary globals SQL file. Prove each required login on the fresh target.
3. Initialize a fresh private target PG with a different system identifier and
   empty application database. Database OIDs may coincide across clusters, so the
   same-cluster different-OID guard is not a fresh-cluster identity proof.
   Transfer only the tracked, size/hash-verified
   synthetic dump through a mode0600 owned temporary file into its tmpfs; source
   and target dump files are mode0600 from their first data byte. Copying uses
   bounded binary children, never text capture, with a24MiB file-size ceiling.
   Source/file/target sizes and hashes must match. Retain
   owners/ACLs during restore. Compare the same logical schema/data/security/role/
   sequence/ledger snapshots before starting target providers or native APIs.
4. Reuse target provider/Kong/API startup with the existing ephemeral JWT secret
   and generated credentials. Route the retained protocol's SQL reader to the
   verified owned target, then prove restored user/session readback, all existing
   TLS/denial checks, logout/revocation, and target revoked/source active isolation
   across the two explicitly owned PG endpoints; final SQL rechecks both cluster
   identities. Source providers resume after dump/equality completion to preserve
   the existing owner readback contract; source native APIs remain stopped.
5. Require complete cleanup of both stacks, dump-transfer files and certificate
   material on success, failure and interruption. Retain only sanitized text
   receipts with source/image/manifest and distinct source/target cluster bindings.

Implementation files are `real_auth_recovery.py` (typed globals and
fresh-target restore), `real_auth_stack.py` (reused startup, nested owner journal/
cleanup and owned-target SQL selection), and `real_auth_rehearsal.py` (a separate
explicit full-run option and manifest approval). Default auth/native/same-cluster
profiles and migration guards remain unchanged. Focused regressions
reject unknown/escalated roles/settings, absent login grants, same cluster identity,
nonempty targets, changed dumps/snapshots and cleanup uncertainty. A final frozen
run on an eligible executor must execute every assertion before claiming this synthetic
fresh-cluster gate. Missing any required fresh proof or cleanup blocks success and
both acceptance flags. No runtime or future task is activated by publication.

Use the separately reviewed manifest with the same four exact qualified image
digests/IDs and compatibility approvals; bind `approved_runtime_source` to the
published full commit/tree and unchanged lock SHA, and add the exact boolean
`synthetic_fresh_cluster_approved: true`. The older same-cluster approval does not
authorize this path. Output must be fresh and outside the checkout:

```bash
python -B scripts/real_auth_rehearsal.py \
  --manifest /tmp/<reviewed-fresh-cluster-manifest>.json \
  --run --synthetic-fresh-cluster --output /tmp/<fresh-owned-evidence-directory>
```

The new flag excludes compatibility/diagnostic and same-cluster modes. The existing
`--synthetic-restore-tls` command retains its qualified behavior and receipts.
PG15 builtin roles and template database ACL expectations follow the pinned
[role catalog](https://github.com/postgres/postgres/blob/REL_15_8/src/include/catalog/pg_authid.dat)
and [initdb source](https://github.com/postgres/postgres/blob/REL_15_8/src/bin/initdb/initdb.c).
The memory guard follows the kernel's
[hierarchy and memory-file contract](https://docs.kernel.org/admin-guide/cgroup-v2.html);
the initial v2 root has neither `memory.max` nor `memory.current`, while each
non-root ancestor must expose both controls for complete readback.

Fresh-source validation passed **768 focused tests in18.89seconds**, including
118 recovery contracts, the retained native/container/restore/migration/Windows
contracts and explicit TLS fixtures. Ruff, syntax, all90 unchanged archive
bindings, qualified-core AST preservation, owner/migration source hashes and
inactive workflow equality passed. The two existing JUnit record-property warnings
remain visible. Binary transfer uses real private POSIX children in fixtures;
database/provider operations use doubles. No actual fresh-cluster/provider/CI
runtime was executed here, and no product/release/full-stack gate is renewed.

The parent-reported saved-executor preflight on frozen
`c673737c57de5dd564c8a9b3678f38bcd1e7250b` blocked before runtime with
`fresh_cluster:hidden_memory_ancestors`. Membership `0::/` and mount root `/..`
exposed a private cgroup view; visible memory16GiB/8.15GiB used, host available
16.61GiB, temporary disk8.70GiB and FD16384/5 did not establish hidden ancestor
headroom. No containers were created or restore attempted. This is a resource
preflight block, not an observed restore failure. Namespace/security settings and
the fail-closed memory guard are preserved.

A standard GitHub Ubuntu24.04 VM with a complete initial cgroup-v2 view is a
possible alternative. A later proposal may normally pull only the four exact
qualified official digests, stop on429 or any acquisition failure, run the same
fresh-cluster assertions and strict cleanup, and retain only a small one-day text
receipt. No activation is included; immutable source/manifest/action pins and a
fresh GitHubFree included-resource/account-wide $0 Stop usage check are required.
No Windows retry or guard relaxation is proposed.

Production roles, secrets, tablespaces, extensions, configuration, backup origin/
coverage, target/server identity and formal BUSINESS/rollback evidence are unknown
and inaccessible here. Even a passing synthetic fresh-cluster rehearsal would
leave production migration/restore, persistent deployment TLS, Windows acceptance
and the full cloud chain unqualified.

### Confirmed Ada library masking and private runtime prefix

The actionable `191f8056` targeted receipt identified failure to load Ada from
`resty/ada/lib.lua:225`, through `resty/ada/search.lua:9`,
`kong/pdk/service/request.lua:26` and `kong/init.lua:655`. Kong exited1 with no
OOM/restarts; all owned resources were cleaned up. Read-only inspection of the
exact cached image then confirmed the harness tmpfs at `/usr/local/kong` hid
the vendor `/usr/local/kong/lib/libada.so`. The unmasked library is mode0775,
owned by kong:root, readable to the harness UID1000; its dynamic dependencies
resolve. The image's named kong user is1001:1001, but that mismatch did not cause
the observed Ada failure.

The pinned [Kong build rule](https://github.com/Kong/kong/blob/3.9.1/build/BUILD.bazel)
installs Ada under `kong/lib`, and its
[package map](https://github.com/Kong/kong/blob/3.9.1/build/package/nfpm.yaml)
places that tree at `/usr/local/kong`. Writable runtime state therefore uses a
separate `/var/run/costflow-kong` tmpfs with the same64MiB/UID1000/GID1000 options
and `KONG_PREFIX` in both ordinary and diagnostic startup. The exact image,
default command, numeric UID, read-only root and retained restrictions stay the
same. Container readback verifies the prefix and exact writable targets/options,
rejects vendor-root ancestor/descendant mounts, and image preflight rejects a
declared vendor-root volume rather than creating persistent storage there.
Offline regression contracts cover that masking cause and restriction drift.
The actual `453aa8d2` compatibility probe passed with complete cleanup; its
first full run failed malformed-bearer status at check five. The subsequent
`ca10994e` full run passed the retained complete protocol and versioned rejection
contract. Both source-bound outcomes remain in the linked archives.

### Targeted Kong startup diagnostic

The executor's `f9b2e28` probe cleared PG transport, then timed out on gateway
readiness. PG, GoTrue and PostgREST remained running; Kong exited1 with no OOM or
restart. Cleanup positively removed both relays/listeners, all four containers,
the internal network and generated files. This establishes a startup failure,
not its cause. The image reports `/entrypoint.sh` and `kong docker-start` as its
defaults. The harness preserves those defaults and uses numeric1000:1000,
a read-only root/config and writable private Kong prefix. None of those settings
is changed speculatively.

Use the existing approved executor manifest, with the exact diagnostic source
commit/tree and retained lock hash reviewed in `approved_runtime_source`:

```bash
python -B scripts/real_auth_rehearsal.py --run --compatibility-probe \
  --diagnose-kong-startup --manifest /absolute/private/approved-manifest.json \
  --output /absolute/fresh/kong-startup-evidence
```

The command retains source/lock/image/approval checks. It creates only one
digest-bound Kong container and an owned internal network, with the same default
command, declarative configuration and security restrictions. The sole diagnostic
environment delta is `KONG_PROXY_ERROR_LOG=/dev/stderr`: the
[pinned Kong nginx template](https://github.com/Kong/kong/blob/3.9.1/kong/templates/nginx.lua)
uses this value for the main error log, so retaining `/dev/null` would suppress
startup errors. Ordinary replay keeps `/dev/null`; access logging stays disabled.
There are no upstream services, relays,
host ports or API requests. It captures the first start with `docker start
--attach` on the inspected owned container ID. The specialized observer has an
ownership nonce and registered PID/create time; its inherited signal mask is
cleared. Both pipes are captured privately in memory for at most15seconds and
64KiB combined, then discarded. Fixed error/path classifications, capture
limits and primitive container state leave the collector, together with an
actionable redacted Lua cause when `init_by_lua error:` appears. The cause is
limited to eight lines/1024characters and eight validated Kong/OpenResty library
module locations with bounded line numbers. All three actual synthetic secret/
JWT values, ownership nonce and private configuration root are redacted across
the full buffer before message extraction/truncation; partial known-secret
suffixes at the capture ceiling are removed too. Generic JWTs, URIs, credential
assignments and private paths are additionally filtered; control codes are
removed. Arbitrary unrelated log lines are not exported. Unknown output is
`unclassified_output`; a hit limit is explicit, so it cannot establish that all
errors were observed. No full raw logs, Env, credentials, DSNs, arbitrary paths or
secret-derived hashes are retained. The logging driver stays `none`.

Observation cleanup verifies identity, uses SIGKILL/reap solely on the observer
(avoiding Docker signal forwarding), then independently removes the exact
container/network/private files and verifies absence. The distinct
`startup_diagnostic_complete` status and exit0 mean capture and cleanup completed,
even when Kong exited1. `real_auth_accepted` remains false; this grants no provider,
compatibility or session acceptance. Missing upstream names are a diagnostic
scope limitation if the emitted classification points to DNS. A subsequent
runtime fix must follow the captured cause; this command is not a full replay.
The first `479e5e57` targeted run captured2120bytes and classified a Lua
initialization error, with exit1/no OOM/restarts and complete cleanup, but its
memory-only generic classifier discarded the causal text. That run establishes
no more specific root cause. The bounded redacted cause is retained before
discard in the subsequent diagnostic implementation so the next run can resolve
the actual error rather than repeat that generic result.

The protocol creates a generated `rehearsal_*@costflow.local` user through real
GoTrue admin API, rejects a bad password, logs in via shipping Business API,
validates its bearer through GoTrue, and rejects invalid tokens and missing/unknown
actor sessions. Shipping Admin heartbeat must create the session through actual
PostgREST; REST and independent read-only SQL must agree before `/auth/me` passes.
Business logout must persist `revoked_at`; the next protected request returns401
`session_revoked`, and heartbeat returns403. Every Business request carries the
shipping2.4.6 client-version header. Business error codes are top-level; Admin
uses `detail.code`. This proves local actor-session revocation, not global JWT
revocation. The compatibility-only probe does not create users or run this flow.

The first real full container execution at `453aa8d2` completed user creation,
rejected password, shipping login and provider token validation, then failed at
the fifth check: malformed bearer status403 versus the retained default401.
Its [byte-identical receipts and bindings](https://github.com/justintanghx/CostFlow/tree/0639d123260a4612c1bd55711a61c38f7265925b/docs/rehearsal/container-auth-20261002)
preserve compatibility success, full failure and complete owned cleanup. That
receipt captured only HTTP403; it did **not** establish `bad_jwt` on the Kong path.

The explicit container profile
`kong_3_9_1_gotrue_2_189_0_403_bad_jwt` follows the pinned
[GoTrue JWT parser](https://github.com/supabase/auth/blob/v2.189.0/internal/api/auth.go)
and [403/error response definition](https://github.com/supabase/auth/blob/v2.189.0/internal/api/apierrors/apierrors.go).
Malformed bearer parsing returns403 with `error_code=bad_jwt`.
[Kong key-auth](https://github.com/Kong/kong/blob/3.9.1/kong/plugins/key-auth/handler.lua)
checks the configured `apikey`; it does not validate or rewrite the bearer JWT.
The unchanged `gateway_401` default still requires401; the separate native profile
and its archived evidence stay intact. Only the container adapter explicitly
selects the versioned profile after exact image/source/manifest qualification.

The profile requires **both** HTTP403 and body `error_code=bad_jwt`; the actual
`ca10994e` full run confirmed both. It rejects identity/token fields at any bounded dict/list depth, requires
shipping Business `/auth/me` to reject the same malformed bearer with401 and
`code=invalid_token`, and independently proves its generated session row absent
before and after those denials. Oversized/deep denial structures fail closed.
These extra assertions remain inside the fifth main check; all15 main checks,
the remaining session/revocation flow and cleanup assertions are retained.
`invalid_token_rejection` records only fixed successful contract/status/error-code
and no-access/session assertions. On failure, status and a fixed allowlisted
provider error-code classification are captured before throwing, with no vendor
message, response body or credential retained. Neither an arbitrary4xx nor an
error code alone passes. The actual full run passed all15 main checks and recorded every successful
rejection assertion in `invalid_token_rejection`. Four owned processes, four
containers, four loopback listeners, the internal network and private files were
positively absent after cleanup. The old failed run remains a separate failure;
its recorded body classification has not been rewritten.

Each run has a300-second deadline and managed SIGINT/SIGTERM handling. Resources
are recorded before creation can fail; cleanup verifies exact ownership before
removing containers/network, terminates only verified native processes, removes
only literal generated private files and checks PID/container/network absence
and known loopback port closure. Cleanup continues after individual failures;
any interruption/cleanup failure stays red, never accepted. Docker outages,
SIGKILL or executor loss can prevent cleanup; retained run ID/resource evidence
supports later narrowly scoped recovery, never global prune/deletion.

An initial `result.json` and an atomic `owned-resources.json` journal are saved
before service mutation; the journal updates resource handles at registration.
The final `result.json` outside Git records exact source/images, sanitized fixed failure
codes and cleanup identities/absence checks. No tokens, response bodies, DB
passwords or provider logs are emitted by ordinary probe/protocol runs. The
targeted startup diagnostic exports only its bounded redacted Lua cause as
described above. The probe must pass before independent
compatibility review; full protocol success plus verified cleanup is only bounded
synthetic auth/session evidence, not production/full-chain acceptance.

Offline contracts use explicit Docker/HTTP/SQL doubles. One Linux-native fixture
proves process/signal/socket lifecycle without starting API/providers; it is not
Windows coverage. Actual runtime acceptance belongs only to the source/image/
manifest-bound passing archive. The checked-in manifest template remains
unresolved, and future executions need fresh approved bindings and authority.
No workflow files are changed by this container integration.
Publishing this ordinary development/integration branch matches none of the
checked repository push filters; no PR/dispatch or Windows activation push occurs.
