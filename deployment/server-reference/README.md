# Parameterized server rebuild reference

The [single latest qualification entry](../../docs/CLOUD_FULL_PLAN_STATUS.md#latest-qualification-native-ten-service-synthetic-chain)
now accepts native ten-service **synthetic** run37412719979, including current-run
protocol/SQL/TLS/worker/retention oracles and first cleanup. No further rerun is
planned. Earlier partial startup/CI-pending paragraphs below are dated history;
they do not override this accepted result. Production reference flags stay inert.
The [existing owner recovery page](OWNER_RECOVERY_SETUP.md#read-only-recovery-inventory--2026-10-06)
records the successful fixed control-plane read, consumed TAT/OneDrive evidence,
one repaired offline source-hash binding and the remaining real recovery inputs.

Latest measured server facts are in the
[2026-10-05 fixed host report and minimum recovery-gap analysis](../../docs/rehearsal/live-host-report-20261005/README.md),
linked from the [single operations handoff](../../docs/READ_ONLY_HOST_INVENTORY.md#latest-accepted-on-demand-observation--2026-10-05).
The existing fixed read route succeeded at **04:26:37 UTC** with ten running
containers. Exact image IDs and resources are now inspectable; metadata coverage,
RepoDigests/platform, configuration, DB/migration state and restore/deployment
parity remain unverified. No production input or execution gate in the inert
reference is populated by this observation. Its snapshot fails the existing full
ten-service deployment floors (15 GiB free and at most 65% usage). Those floors
do not gate read-only metadata or decide bounded single-database restore
feasibility; that path uses measured decode/PGDATA peaks and memory load with
accepted per-operation reserves, unchanged isolation and $0 new resource spend.

This repository now carries the runtime definition inputs for the observed
five-service Supabase core and CostFlow's Business, Admin, AI, projection and
retention services. `runtime.reference.json` is an **inert definition**, not
Compose and not a deployment command. All services are disabled; every external
production parameter is null; production parity and execution readiness remain unverified.

A production-equivalent Compose cannot yet be claimed: active source
Compose/overlays, image digests, effective environment, persistent mounts,
network/TLS policies, legacy schema baseline and resource constraints have not
been read. The default validator reads repository references only. The optional
private offline resolver writes reviewed staging Compose without reading target
env/config contents or invoking Docker, DB, credential stores or the server.
Filling inputs or placing the output on a server grants no execution authority.

The later [actual synthetic cloud startup record](../../docs/rehearsal/synthetic-staging-startup-20261005/README.md)
qualifies eight canonical service processes across serial phases, using an
explicitly different ordinary PG15.8 support DB. Supabase PG image acquisition
and Admin's fixed package index remain blocked. It records real health, strict
API readiness, Auth/pooler migrations, retention and partial projection results,
plus exact cleanup and failed disk/PID1 deadline assumptions. Separate corrected
deadline probes do not retroactively qualify the earlier service lifetimes or
make the ten-service target ready. Production gates and reference flags remain
unchanged.

The separate [bounded projection fixture follow-up](../../docs/rehearsal/synthetic-projection-fixture-20261005/README.md)
uses one cached ordinary PG15.8 and preserved native Python3.13.7. The retained
empty-FLOW builder, four-job bootstrap and five real import jobs now complete;
SQL and provider project-summary readback agree on50.00. This closes the fixture
prerequisite only. Original image identities, Supabase/Admin blockers and failed
deadline/disk assumptions remain distinct. All temporary resources were removed.

An [authorized one-attempt Admin build using the portable official-PyPI default](../../docs/rehearsal/admin-pypi-startup-20261005/README.md)
subsequently reached the dependency step but failed with an empty FastAPI
candidate set. Its log does not identify an HTTP/policy/DNS/TLS cause. No retry,
Admin process or acceptance followed; exact cleanup restored the baseline.
The previous Tsinghua403 and this unclassified failure remain distinct. Source
portability was implemented, while that attempt did not qualify Admin startup.

The [bounded same-source diagnosis and corrected Admin startup](../../docs/rehearsal/admin-pypi-diagnosis-20261005/README.md)
then identified Docker proxy-host DNS `EAI_AGAIN`, before CONNECT/TLS/HTTP.
Per-build addressing used the normal native-resolved endpoint of that same
approved proxy; no daemon/domain/trust policy changed. One corrected official
PyPI build passed and the actual isolated synthetic Admin process returned
health200, missing-authorization401 and docs/openapi404. Earlier failure records
remain intact. Nine canonical service processes have now been observed across
serial phases; exact Supabase PG remains unqualified. The new local image has
no RepoDigest and was removed after checks. Full auth, simultaneous ten-service
Compose/TLS, real-data recovery, production capacity and deploy/rollback gates
remain unqualified; reference execution flags are unchanged.

The [existing CI resource and ten-service acceptance plan](TEN_SERVICE_CI_ACCEPTANCE.md)
now binds a successful exact PG pull in the retained Linux job to a proposed
future serial acceptance stage. It adds read-only observation/snapshot and
private-record consistency modes and an explicit current-run ten-service
executor to the existing synthetic API rehearsal entry. The executor performs
protocol/SQL/worker checks and retained owned cleanup; its native CI run remains
pending. The [single-DB worksheet](SINGLE_DB_RESOURCE_PLAN.md) separately budgets
the existing175MB object's retrieval, decode and one-DB diagnostic phases.
The old CI job is completed/cancelled; fresh COW storage, free space, cgroup
headroom, included minutes and current-run protocol/cleanup evidence remain
required. No new CI stage was activated and no ten-service acceptance is claimed.

## What is defined and checked

The owner-observed versions are `supabase/postgres:15.8.1.085`,
`supabase/gotrue:v2.189.0`, `kong/kong:3.9.1`,
`postgrest/postgrest:v14.12` and `supabase/supavisor:2.9.5`. These are tags observed
by the owner, not verified digests or evidence of matching production settings.
The cached ordinary PostgreSQL 15.8 rehearsal image is not this Supabase image.

Each service has an image input, effective-environment inventory, explicit secret
references, reviewed command, resource/stop/restart policy, mount ownership,
network input, startup prerequisites and liveness/readiness distinction.
Projection and retention share the Business image. Production parameter entries identify
an owner and purpose; `secret_locator` and `existing_key_locator` refer to private
custody/injection locations, **never secret values or copied key material**.
Complete environment inventory is required in addition to the enumerated minimum
variables, so unlisted SMTP/OAuth/auth-hook/feature flags cannot silently vanish.
Product Dockerfiles currently use floating bases and unlocked package installation;
accepted immutable prebuilt images and source/dependency provenance remain inputs.

Eleven upstream files are retained unchanged with SHA-256 and Apache-2.0 license
from [Supabase commit 43ffe6b](https://github.com/supabase/supabase/tree/43ffe6b067772a7cfa0ff975bbac6f44b5d59708/docker).
They supply reviewable DB role/settings and pooler initialization, pooler tenant
configuration, Kong declarations/entrypoint, and Compose service/health examples.
That upstream commit defaults to PG17/Envoy and newer Auth/REST/Kong/Supavisor;
only its PG15 override matches the observed PostgreSQL tag. Production compatibility of the
other templates with the observed versions is unverified. **Do not run the
archived Compose, initialization SQL, pooler eval or gateway entrypoint.** Its
additional Studio/Storage/Realtime routes are examples, not a claim that those
services exist or are absent on the source server. Existing CostFlow route
snippets and SQL/Dockerfile inputs are separately hash-bound in the definition.

Use the existing locked Python environment for this read-only contract check:

```bash
python -B scripts/server_rebuild_reference.py
python -B scripts/server_rebuild_reference.py --synthetic-plan
python -B scripts/server_rebuild_reference.py --recovery-audit
```

Exit 0 means the inert definition and repository file hashes are valid. The
result still says `ready=false`, `execution_supported=false` and
`production_parity=unverified`. It reports inventory and derived-default counts.
`--synthetic-plan` shows nonsecret settings and generation recipes; it neither
generates credentials nor runs the component or any service.
Modified artifacts, missing references, cycles, enabled services, populated input
values or acceptance claims fail closed. There is no `--apply`. The optional
[private offline staging resolver](STAGING_RESOLUTION.md) derives an incomplete
binding with `--staging-template` and writes reviewed ten-service Compose JSON
with `--resolve-staging`; it invokes no Docker/server and grants no execution.
The recovery audit lists source/build/dependency hashes, configuration and secret
locator names, per-service migration prerequisites and the repository default
backup route's gaps. It never reads installed scripts, credentials or the server.
Use the [single deferred operator package](../../docs/rehearsal/daily-diagnostic-owner-update-proposal-20261003/README.md)
for the preserved Content update and resource worksheet. The current
[one-page owner setup](OWNER_RECOVERY_SETUP.md) consolidates actual-production
barriers, exact future verification and what becomes autonomous after setup.

## Verified provider component and derived development defaults

The 152 production parameters are a discovery inventory, not an owner form.
The component profile derives 17 fixed defaults and 15 run-time values;
120 parameters are inapplicable to the bounded component. It needs zero owner
form fields. Four production discovery bundles cover deployed configuration,
database recovery, persistence/custody and approved target/policy. Each parameter
belongs to exactly one bundle. Capture existing sanitized source inventories and
evidence for those bundles instead of asking 152 individual questions. Synthetic
defaults never fill unknown production values.

The retained component receipt records the official
[GoTrue v2.189.0 release](https://github.com/supabase/auth/releases/tag/v2.189.0),
source commit `4fa66ba71d8c55b5c95cd5635766ed8bbae6d96a`, and hash-verified
Linux x86 release binary. Its 69 migration files matched the tagged source.
No local source build occurred: no usable installed Go SDK was found. The binary
contains Go 1.25.8 build metadata; that is not an installed compiler.

Against the existing ordinary PostgreSQL 15.8 image, the official provider passed
bad-password rejection, password login, signed JWT verification, user lookup,
refresh rotation, persisted session and password-hash readback, local logout and
post-logout refresh/access rejection. Cleanup verified the exact owned process,
container and network absent and the loopback listener closed. Earlier failures
remain preserved: tool PATH, required port-binding readback, then auth migration
permission denied in `public`. The successful synthetic setup used the retained
`auth,public` role search path and `pgcrypto`, without elevated auth-role flags.

The profile binds that official artifact and cached PG identity, a fresh
`costflow_shadow` database, exact owned internal DB network with no published DB
ports, a loopback-only provider, bounded resources and $0 incremental spending.
Passwords and JWT keys are generated per run in memory; temporary owned PG
credential files must be removed. SMTP, OAuth, hooks, AI and the eight other
services are unused. Verified local assets are prerequisites, not owner questions.
The narrow adapter PATH fix includes `/usr/local/bin` so the existing Docker tool
can be found while retaining a fixed scrubbed environment.

This profile is reviewable data, not a new executor. Its generation recipes and
limits fail closed on mutation. The official binary does not qualify the GoTrue
container digest; ordinary PG15.8 does not qualify the owner's Supabase image.
The retained strict full-adapter port-binding gate remains unchanged and
unqualified. Exact-container compatibility, full-stack acceptance and production
parity remain false. Component receipts belong to the earlier clean project
commit `4ce90be886e5684e9b46e4b702177206d3faa22d`; they do not claim execution of
this subsequent metadata/PATH change.

## Startup and recovery constraints

Start with the [scope-specific owner sequence](OWNER_RECOVERY_SETUP.md) and measured
existing-resource/$0 budget: one same-host isolated DB restore first, then bounded
component recovery where measured sizes fit; synthetic/sanitized ten-service
rehearsal uses existing cloud CI. This full-stack resolver's distinct-target
contract does not constrain the no-network same-host diagnostic.
Choose **restore or empty initialization**, never run empty-volume init over a
restored source volume. Capture the complete database scope: application
`postgres`, Supavisor `_supabase`/`_supavisor`, any other discovered databases,
global role/membership/owner/default-ACL/RLS state and extension/settings evidence.
Supavisor owns its metadata migrations and tenant writes; GoTrue owns its auth
migrations. Their startup writes must remain behind target/backup approval.

Repository Business 001–086 files are a hash inventory, not a complete empty-DB
bootstrap. The retained migration engine applies checksum-bound 013–086 against
an established domain baseline. Restore that independently reviewed baseline or
supply a reviewed definition before applying pending ascending migrations. Never
substitute the synthetic 086 fixture, manufacture a ledger or replay changed
already-applied SQL. On empty bootstrap, canonical Admin `schema.sql` creates
UUID session/user IDs before 032 closes ACL/RLS. Existing non-UUID session/user
IDs now fail the first Admin schema statement with SQLSTATE42804 before any
setup DDL, rather than being dropped or recreated. Other restored columns,
constraints and semantics still require the independent schema oracle.
Actual local synthetic PG15.8
checks confirm UUID preservation, session permissions, pending migrations through
086 and unchanged checksum-drift rejection; see the
[health/bootstrap preparation](../../docs/rehearsal/compose-health-bootstrap-20261005/README.md).
This does not establish a production baseline. FLOW cold initialization is
restricted to independently verified owned empty state.

`ai_gateway_role.sql` is an inert source input containing a password placeholder;
its existing-role path does not verify privilege flags. Provisioning needs private
credential injection and positive/negative role readback. AI persistence covers
all five tables, including protected `provider_secrets`; this validator never
reads or exports that table. Auth/JWT/API-key relationships, least-privilege DSNs,
RLS and pooler session/transaction behavior need explicit readback.

Bring up DB-backed auth/REST and pooler only after their schema/metadata gates,
then the gateway and CostFlow APIs, then one projection worker. A process or HTTP
health response does not prove migration, authentication, permissions, durable
jobs or restore success. The production retention snippet carries destructive
`--apply --target prod` flags: the reference never starts it. Deletion policy,
schedule, approved target and bounded outcome require separate owner approval.

Backups additionally cover actual PGDATA and `/etc/postgresql-custom` pgsodium
material, all discovered persistent mounts/files, Kong/pooler/service config and
existing TLS/key custody. A single database dump or image pull is insufficient.
Use the retained [restore preparation](../../docs/RESTORE_PORTABILITY_PREPARATION.md)
and [storage lifecycle runbook](../../docs/STORAGE_LIFECYCLE_RUNBOOK.md) for
bindings and readback. Never transfer backup data, export secrets/private keys or
delete source/unowned volumes as part of this static reference workflow.

## One-time source discovery required for exact parity

An authorized owner must obtain and compare these facts without publishing
secret values. No source server connection has been made in this task.

1. Active Compose plus every overlay, command/entrypoint, image RepoDigest/platform,
   deployed CostFlow source/dependency identity and service inventory. Determine
   whether additional Studio/Storage/Realtime/functions/analytics services exist.
2. Effective environment **key names, approved nonsecret settings and private
   credential references**; JWT/API-key/DB-role relationships, auth signup/email/
   redirect/provider settings and pooler tenant/mode. No raw `.env` or secret dump.
3. Mount source/destination/type/ownership, actual PGDATA, DB custom config and
   decryption-key custody; gateway declaration/entrypoint and existing TLS mount
   metadata, proxy/bindings/network aliases/egress. Preserve real paths as private
   required inputs; do not embed production paths or addresses in this repository.
4. All database names/versions/extensions/effective settings; role attributes and
   memberships; baseline table shapes, owner/default ACL/RLS and migration ledger
   hashes. Reconcile legacy domain declarations and canonical UUID sessions.
5. Existing backup completion/readback/PITR scope, restoration/decryption owners,
   target approval, startup/cutover/cleanup identity and application recovery
   acceptance inputs. Backup content and provider credentials stay private.
6. Existing CPU/memory/pids/pool/disk/log budgets, worker concurrency/leases, restart
   and stop policy, retention ownership/schedule and measured recovery objectives.
   No additional host, storage, provider calls or paid operations are assumed.

After that comparison and review the retained offline resolver can produce the
target configuration. Its input assertions remain unverified until authorized
live readback. A separate accepted operation must qualify complete restoration,
startup writes, resource peaks and all detached-service lifetime/cleanup controls
on the approved isolated target. Configuration output alone establishes neither
exact production reconstruction nor parity.
