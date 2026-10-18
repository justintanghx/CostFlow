# Fixed public cloud backend fixture — preparation only

`python -m scripts.cloud_backend_fixture` validates the fixed public vendor
defaults and prints a plan. It does not inspect Docker, read private inputs or
create resources. The candidate has not been run or qualified on Docker.

The original micro execution option is `--run-fixed-public-fixture`. This is source
preparation for a later independently reviewed and authorized backend check;
its presence does not authorize execution. It has no request, path, SQL,
archive, credentials, image, budget or admission options. The fixed program
creates new template0 seed/restore databases in its own target container. The
two fresh databases share one new cluster and one owned volume; this observes
backend mechanics and does not qualify an isolated target or cross-cluster
migration. Its256MiB PGDATA budget is a soft watch threshold; whether it fits
initialization remains unverified and is not inferred by increasing the budget.
Its literal seed contains one schema, one table, three rows and one small index.
It adds no functions, triggers or extensions; built-in plpgsql is the expected
template0 baseline. No business fixture or restricted regression is invoked.

The custom dump is generated inside that target from the literal seed. Its
base64 client capture is capped below64KiB, and compression and retained zstd
decode each enforce a1MiB output-file cap. The decoded bytes must exactly match
the internally generated archive. No external archive is accepted. Restore
uses stdin and exact catalog/row readback. The fixed public run shares the
private path's owner/ACL-preserving dump and restore flags, without adding roles.
It also shares the private adapter's container isolation, OwnedStack volume ownership, reserve
watching, deadlines, child cleanup and identity-checked file cleanup.
Fixed-image identity, finite inspection, layout/bootstrap, bounded startup
observation and cleanup mechanics live in `_FixedPGRun` in the existing
`cloud_disk_restore.py`. The public module delegates to those mechanics and
retains only its plan, literal seed and micro roundtrip. The backend never
imports the public fixture module. Mechanism reuse does not confer admission
or copy the public fixture's resource limits into a private caller.
Both callers now mount their newly owned empty named volume at
`/var/lib/postgresql`, using normal initial Docker copy-up from that fixed image
directory. The supplied read-only image observation recorded105:106/mode0755
there and no `data` child. The later public sample qualified only its exact
fixed three-row roundtrip; it did not execute the private caller.
`PGDATA`, initdb, temporary PG and the final vendor `data_directory` all remain
`/var/lib/postgresql/data`. The fixed nonroot user creates that new child through
the unchanged entrypoint; no parent/host chmod, chown, root or capability repair
is added.

After PG container creation, the same probe at `/work` still observes the entire
owned volume, including its root, data child and any other copied contents.
The preflight rechecks volume ownership and exact mounts, rejects any copy-up
contents through the existing unexpected-content retention rule, and requires
parent105:106/mode0755, a real directory, write/search access and an absent
`data` child (including no dangling symlink). The shared bootstrap repeats the
fixed checks before invoking the entrypoint, and rejects a nonempty parent.
Normal copy-up is not assumed successful: wrong ownership/mode, read-only
backing, preexisting PGDATA or unexpected copied files block without repair.
Creation, work and cleanup bind the fixed parent destination to the same
owned volume; an unexpected mount is retained. All existing reserve/inode and
whole-volume soft-budget thresholds remain unchanged.
Public output uses a new, exclusively created0700
`/var/tmp/costflow-public-fixture-<run-id>` task directory, independent of
`/workspace` and environment temp-directory overrides. Existing directories or
symlinks are never adopted. Root/file identities remain checked throughout;
successful cleanup removes only the exact owned files and empty directories.
Uncertain identities or unknown files retain the task directory with an
incomplete cleanup receipt. After admitted construction only, the private caller
uses a separate exclusive `/var/tmp/costflow-private-restore-<run-id>` root with
the same identity/cleanup rules. Its input root remains unchanged; no real input
is staged here.
Controller `statvfs` watches the scratch filesystem; Docker probe `df`/`du`
separately watches the owned PGDATA filesystem. The public sample retains its fixed4GiB/10000-inode checks; the private caller
uses its existing validated policy limits. Neither observes Windows backing-volume
free space. Logical filesystem headroom does not establish host capacity;
moving scratch does not admit execution, and the Ubuntu VHDX host location
remains unknown.

The new startup identity includes a fixed bootstrap and the original image
argv. A16MiB private `/etc/postgresql-custom` tmpfs receives only the14 retained
hash-bound public defaults, mode0400; their hashes and modes are read back.
There are no host binds. No host key is supplied: the image's pgsodium helper
may generate its own ephemeral key there. The image digest/config identity,
startup argv, wrapper, mounts and resulting container settings are checked.
The fixed bootstrap PATH includes `/usr/local/bin`, where the image provenance
places `docker-entrypoint.sh`; the image startup argv is preserved. OwnedStack
failures produce sanitized blocked JSON and the actual cleanup receipt. An
outer failure without a receipt explicitly reports cleanup as unverified.

Both callers retain `primary_error` and `cleanup_error` separately, including
when the overall error is cleanup-unverified. Both callers use one
fixed Go JSON projection containing every existing identity, isolation and
cleanup input; optional absent fields use map lookup, and the existing64KiB
per-stream command-output rejection remains. Raw inspect and provider errors
are never exported. Public and private execution now use the same finite inspector.
Readiness checks the fixed owned PG ID and state before and after each probe;
an exited/dead/removing container blocks immediately with its exit/OOM state.

Both callers use an owned `start --attach` observer with closed
stdin and private pipes. The existing collector drains both pipes on a separate
thread while readiness runs, with at most64KiB combined capture and a15-second
window; readiness retains its120-second bound. Each stream is reconstructed
independently, ANSI-normalized and redacted before their bounded excerpts are
merged; interleaved reads cannot split a known password match. The final exported
excerpt is at most4KiB. Existing exact PID/create-time, environment marker and
command checks precede SIGKILL of the observer client, which cannot be forwarded.
The client is registered before collection and
rechecked during cleanup. The two-client allowance, container budgets,
`--log-driver none` and Docker global logging configuration are unchanged.

`docker start --attach` forwards catchable signals by default and has no
`--sig-proxy` option. This candidate does not add such a flag. Normal15-second
observer reclamation is safe; an old supervisor recursively sending TERM on
early cancellation is still unsafe. Required minimal supervisor delta:

1. Send early-cancel TERM/INT only to the exact owned controller PID, never to
   its whole group or all descendants. The controller installs temporary
   handlers before resource work (and, for private execution, only after admission) and defers signals across observer registration
   and cleanup. It reclaims the exact observer with SIGKILL before other cleanup.
2. Do not send catchable signals to any remaining descendant until attach
   observers are verified absent. At the unchanged hard cutoff, reclaim only
   existing identity-verified owned processes using SIGKILL, observers first;
   unknown identity or missing cleanup receipt stays blocked/unverified.
3. Bind and independently review that external supervisor implementation with
   this exact source candidate before any further run. Its old descendant-TERM
   path has not been changed or verified by this source-only delivery. No claim
   of signal isolation under that old supervisor is made, and execution remains
   blocked pending this external binding. No automatic rerun is authorized.

Both callers separately record PG start attempted and client dispatched. An
observer is published before Popen; a returned Popen marks dispatch immediately,
even if thread startup fails. Such a failure retains `execution_performed=true`
without claiming PG reached readiness, and precise client cleanup still runs.

The13f131b3 local attempt exited before readiness and its original cleanup was
unverified; later manual cleanup does not alter that receipt. The subsequently
supplied63b90b7d diagnostic established an initdb permission failure on the
existing PGDATA directory, with successful original cleanup. The failed volume
root's numeric owner was not recorded and is not inferred. The new layout
addresses that diagnosed configuration mechanism; it is not a successful
Docker/PG startup or restore result. Pure-code Go-template, pipe-concurrency,
mocked-metadata shell and failure-injection tests cannot provide that result.
No automatic rerun is authorized by this source preparation.

Image identity is store-specific, with both client/server API at least1.49.
The actual `DriverStatus` containerd marker plus `overlayfs` selects containerd;
explicit classic `overlay2`/`vfs` metadata without that marker selects classic.
Unknown, conflicting or missing store metadata blocks before volume creation.
Docker release numbers do not select this branch.

Only the two fixed references are supported. Hash-bound public metadata binds
the PG top-level index to its single approved linux/amd64 leaf and config;
BusyBox has one fixed leaf target/config. Image readback checks platform,
startup/volumes and every ordered RootFS diffID against that config. Image
projection uses safe map lookup only for the known optional Entrypoint and
Volumes fields. Missing/null and the corresponding empty value agree only
when the bound fixed config has no value; nonempty changes and missing
identity, RootFS or Descriptor fields still reject. Classic
inspect/container Image must equal config digest. Containerd checks target
Id/Descriptor and a separate explicit-platform leaf Id/Descriptor. Creation
uses the original immutable target reference and `--platform linux/amd64`;
container Image must equal top-level target, and ImageManifestDescriptor must
equal the approved leaf. These are distinct identities, never an OR fallback.
Creation snapshots the typed contract for cleanup, which also checks reference,
platform, owned ID/name/labels/request binding. A missing typed contract or leaf
descriptor cannot downgrade to classic or image-only ownership.

The admission pin remains `None`, and private admission still precedes input
paths, credentials, handlers, Docker or child processes. Private request and
admission schemas are now v2: `runtime_startup_sha256` binds the complete fixed
bootstrap/startup body, separately from the vendor-only `image_startup_sha256`.
Old v1 approvals and mismatched runtime identities reject. The result records
the literal created argv hash, including its intrinsic expiry arguments; the
new backend/source/runtime must be independently rebound before any pin opens.
Private limits come only from its existing policy (including1800-second total,
90-second cleanup,180-second decode and the selected memory/PGDATA budgets),
never from the public micro profile. The private sequence is source/decoder
hashes, bounded decode and result hash, then PG creation, layout verification,
owned attach/readiness and stdin restore. Volume/probe checks remain active
during decode; no PG container exists then. A layout failure is consequently
discovered after decode and still blocks PG startup. Relative expiry is sampled
after all decode/hash work, rounded down, with the existing5-second kill grace
inside the sampled work budget and the90-second cleanup window retained.
Create/layout/attach scheduling delays, late daemon requests and controller
loss still do not provide a hard realtime expiry or guaranteed cleanup. No
Docker clock binding, replacement PG container or new startup parameter is
introduced. The existing offline capacity planner now requires separate
filesystem/Windows backing observations and budget bases; legacy single-volume
inputs block. Shared packet migration belongs in its own test-only commit. Arithmetic never admits
private execution or proves actual capacity.

The independently reviewed5ab1f9f8 public pass covered one new cluster, two
fresh databases and three fixed rows, with automatic zero-resource cleanup.
It did not exercise custom roles/GRANT or verify owner/ACL readback; preserving
restore flags alone is not ACL migration evidence. It does not qualify the
new private path, real input custody, capacity, cross-cluster or full recovery.
A public result never admits private apply or marks backend,
storage, complete recovery or application recovery qualified. A micro pass
cannot establish real dump capacity, extension compatibility or business
coverage. Disk watching remains a soft reserve check; hard aggregate disk
quota and cleanup after controller loss remain unproved. Missing images fail
without pulling. This preparation changes no workflow, permissions or pin.

## Offline pristine cluster-script preparation

The existing backend now has an explicit v3 request/admission branch carrying
`cluster` (`costflow.cluster_script.v2`). v2 custom archives keep their existing
path. The v3 contract accepts only a trusted native PostgreSQL15 pg_dumpall
artifact with compressed/decoded identity, a provenance receipt, an independent
source-initdb-baseline receipt, an oracle bound to the decoded SHA and a task
bootstrap absent from the complete source role inventory. It does not interpret,
rewrite or skip SQL, and is not an arbitrary-script sandbox. The pin remains
`None`; older approvals cannot activate the v3 branch.

`cloud_cluster_script.bootstrap` sources the pinned vendor entrypoint only for
its initdb functions. INITDB_ARGS are empty; encoding/locale/auth/startup are
compiled fixed values. It starts using the newly generated PGDATA configuration,
empty shared_preload_libraries, socket-only connectivity and the existing
unprivileged owned container. It never runs vendor application init scripts or
borrows the vendor preload configuration as a pristine baseline. The new body
and bootstrap role have distinct startup identities. No new runtime qualification
is asserted for the entrypoint hash, locale, binaries or libraries here.

Native in-container psql uses `-X`, no password prompt, fixed local socket,
ON_ERROR_STOP and SQLSTATE-only diagnostics, without a cluster-wide transaction.
The original dump reaches its stdin unchanged. The extra task bootstrap remains
until the entire task cluster is destroyed. Only bound ALTER DATABASE OWNER for
postgres/template1 is added. Encoding/locale/provider/tablespace and all database
metadata must match. Non-default database ACLs/settings block, except explicit
support for the exact initdb template1 CONNECT/owner ACL bound to its source
owner. Parameter ACLs, role security labels and external tablespaces currently
block. There is no generic duplicate-object error exemption.

Success requires independent global-role/membership fingerprints and per-database
native schema/data SHA-256 oracles, plus explicit schema/extension-version/owner/
default-ACL catalog fingerprints. Public schema is included. Only the unchanged
initdb plpgsql bootstrap owner is normalized across the two bootstrap identities;
its complete target baseline row is checked before/after. Fixed initdb system
objects, template0 and the task role must stay unchanged; the source baseline
receipt must separately attest the same scope. Exit0, input EOF or a completion
SELECT cannot replace these oracles. Native serialization must be qualified with
the pinned client/server version; nondeterministic output fails comparison and
is not silently normalized. Credential values are never exported or qualified.

The fingerprint contract is explicitly versioned: `costflow.cluster_oracle.v2`,
`costflow.cluster_globals.v2` and `costflow.cluster_initdb_baseline.v2`. Old v1
contracts/oracles are rejected; old hashes cannot be relabeled as new evidence.
The existing globals/task queries also return the three PG15.8 initdb memberships:
pg_read_all_settings(3374), pg_read_all_stats(3375), pg_stat_scan_tables(3377)
to pg_monitor(3373), each with grantor OID10 and admin=false. Both role names/OIDs,
the exact three-row set, and OID10's bound local bootstrap name are verified.
The four OID expressions are explicitly cast to bigint for JSON numbers; PG15
serializes uncast OIDs as strings, which the strict typed proof still rejects.
Only after this proof may those three grantors use a fixed initdb identity marker
in the global fingerprint. Every other pg_ or business membership/grantor remains
strict. Source/target baselines verify the same identities before/after; there
is no blanket pg_ exclusion or global replacement of bootstrap names.

Only the compiled public fixture requests optional decomposed query results.
On oracle mismatch it records at most16 path/kind/type differences, with the
whole diagnostic capped at4KiB, before owned cleanup. Values, arbitrary key text,
SQL and stderr are not exported. Optional snapshots are bounded at64KiB per side
and use the existing query/native-hash results, with no extra database query.
For initdb proof rejection, the same bounded path/type diagnostic identifies
source_initdb_baseline, source_baseline_recheck or target_initdb_baseline using
the existing task query output. Private baseline diagnostics default to None.
Unavailable/truncated/failed diagnostics never replace the primary mismatch,
relax equality, extend deadlines or prevent cleanup. Private callers request no
details and receive no public diff output. Native schema/data mismatches identify
their database/section leaf; the hashes do not establish a deeper semantic cause.

`--plan-cluster-script` exposes a fixed public fixture definition in the
existing fixture module. `--run-fixed-public-cluster-fixture` selects its fixed
real entry with `runner=None`: the retained bounded client/resource guards,
parallel owned startup observer and identity-checked cleanup. It accepts no
SQL, DSN, image, path or budget arguments. Injecting `subprocess.run` is rejected.
Controller reserve and pinned cached-image identity checks precede creation of
the owned volume or containers. No image pull is permitted. This defines two sequential fresh
clusters with distinct bootstrap identities: fixed owner/reader/member roles,
two application DBs with3 rows each, GRANT/REVOKE/default ACL and sequence state,
native pg_dumpall, strict source readback and native schema/data oracles, complete
source destruction, then a new pristine restore target. Target creation requires
verified source container/probe/volume cleanup; any failure stops without retry.
The public-only fixed budget is600 seconds from source start, with each phase's
deadline bounded by min(phase start +300 seconds, overall deadline). Run and
owner share that deadline and do not extend it during cleanup. Each phase reserves
90 seconds for cleanup, leaving at most210 seconds for work. The source phase
also preserves the target's90-second cleanup window. Each active PG has768MiB
memory, no swap and a512MiB PGDATA watched soft threshold. CPU/PID,4GiB reserve,
inode, client, input/output and observer limits remain unchanged. The512MiB watch
is not a hard quota; overshoot and controller-loss limitations still apply.
Private limits and admission are unchanged; the real private pin remains `None`.
CLI availability does not qualify or authorize a real run: fresh local capacity
evidence and independent review are still required. No real run occurred here.
Mid-script SQL errors, early quit/truncation before DB2, oracle drift and cleanup
failures are covered only by offline mocked tests in this delivery.

No real backup, credential or production connection was read, no container or
image was created/pulled, and no successful old public micro was repeated.
Actual native dump/psql roundtrip, extension compatibility, peak budgets, image
availability and daemon filesystem/backing capacity still require separately
authorized qualification. This is source preparation, not backup acceptance.

## Fixed non-secret compatibility inventory — review only

[`restore_compatibility_readonly.sql`](../scripts/restore_compatibility_readonly.sql)
is a fixed PG15 catalog projection, separate from `GLOBAL_SQL`. It has no
connection target or authentication configuration and is not executed by any
restore entry. No database, container, fixture or production operation is
authorized by adding this file. The private admission pin remains `None`.

The SQL uses one repeatable-read, read-only transaction, statement timeout5s,
lock timeout1s, fixed pg_catalog search path and ROLLBACK. Its only relations
are pg_roles, pg_database, pg_tablespace, pg_extension, pg_namespace,
pg_auth_members and pg_db_role_setting. Only explicitly projected pg_roles
OID/name/boolean privilege flags/connection limit are read. DB settings are
reduced on-server to names and counts; no setting values, role config,
comments, authentication columns, connection options, business or Vault rows
are requested/exported. ACL output contains only NULL/default/template1-initdb
booleans and ACL item counts; no ACL text. Extension configuration output is
only a table count. Extensions belong to the current connected database;
the database/role/membership/settings projections are cluster-wide. Template0
appears as catalog metadata only; never connect to it.

Future execution, separately authorized, must use an existing approved local
connection with PGCONNECT_TIMEOUT=5 and noninteractive psql flags
`-X --no-password --quiet --tuples-only --no-align --set=ON_ERROR_STOP=1`.
Do not discover credentials, change privileges, pass a DSN/token in a command,
echo environment/configuration, or load startup files. The approved bounded
client supervisor must enforce60s total (including connections) and65536 bytes
combined stdout/stderr across the complete collection, not per database.
Only postgres and template1 are proposed connections; additional discovered
databases require scope review. Do not run this SQL without those external
bounds: SQL cannot enforce connect timeout, aggregate client output or the
overall collection deadline. On timeout/output/permission/error, stop the
owned client, discard partial output and record only a fixed failure class;
never publish raw server/client errors, retry with another account or raise
limits. Closing the connection rolls back the read-only transaction.

The SQL separately blocks on catalog limits (16 databases,128 roles,
64 extensions per database,512 memberships,256 DB-setting entries,32 preload
modules), unsafe/null identifier projections or a JSON row over65535 bytes
(plus the output newline). It returns a fixed blocked envelope instead of a
partial inventory. Its narrow ASCII identifier/module/locale/version formats
may reject legitimate unusual names; this is an unresolved compatibility
case, not authority to loosen admission. A successful inventory is still
`observed_not_admitted`: current configuration cannot attest an old snapshot,
restore success, extension functionality, credentials, external key custody,
complete backup coverage or capacity/time budgets.

### Source bootstrap identity parameterization — bound preparation

Keep target `BOOTSTRAP`/cf_restore_<32hex>, OID10, source-role non-collision,
pristine initialization, exact three initdb memberships and private pin unchanged.
Do not replace the target regex with general `NAME` or add a CLI role override.
The opt-in `costflow.cluster_script.v3` adds `source_manifest` with exact keys
schema=`costflow.cluster_source_manifest.v1`, origin=`backup_snapshot`,
decoded_sha256, bootstrap={oid:10,name:<bound source role>} and
database_metadata_sha256={<each non-template0 DB>:<protected-metadata digest>}.
The contract's provenance_sha256 must equal the manifest digest; its decoded
hash, complete DB set and source-role inventory must agree with the oracle.
Current-observation inventories are not this contract. Hash equality checks
declarations, not source authenticity or snapshot consistency: independent
source/baseline/oracle evidence and pinned admission remain mandatory.

Only explicit `source=True` capture/source-baseline verification consumes that
identity. The source query includes every role before checking target-name
non-collision. Source OID10/name and every OID/name/admin field in the exact
three initdb membership rows must match; target verification still requires
its own cf_restore_<32hex> identity. Source proof hashes have the separate
`costflow.cluster_source_initdb_baseline.v1` domain.
Keep the actual source bootstrap role in the global inventory; exclude only
the separately bound, absent-from-source target bootstrap. Normalize only the
three verified builtin grantors to the existing fixed marker. All other role,
grantor, owner and ACL comparisons remain strict. No private gate is opened.

The new oracle is `costflow.cluster_oracle.v3`; public v2 keeps its original
C.UTF-8/default-ACL/no-DB-settings restrictions and default startup bytes.
Bound v3 permits only UTF8/libc/pg_default and the two compiled locales
C.UTF-8/en_US.UTF-8. postgres/template1 must share collate/ctype; that bound
locale selects initdb and changes runtime_startup_sha256. It is not a free-form
startup parameter. Image locale availability remains a native qualification gap.

Existing DATABASE_SQL output is projected inside the controlled process:
non-NULL ACL becomes {entries,sha256}; DB settings become {keys,sha256} with
role scopes/key names only. Digests retain every complete key=value string,
ACL grantor/privilege/grant option and multiplicity; only records are sorted.
Values are never copied into the bound manifest/oracle/diagnostic output.
The exact protected metadata digest for every DB must match the independently
bound source manifest, and restored metadata must match the complete source
oracle. Counts/key names alone or a missing digest reject. No JWT/configuration
values are inferred from current metadata. Fixed startup/path/preload settings
remain rejected, even if named in a manifest. Bound capture forbids decomposed
diagnostic snapshots. Native pg_dumpall input remains untouched: there is no
added ACL/settings repair SQL, skipped check, general grantor replacement or
REASSIGN OWNED. The existing bound owner correction for postgres/template1 stays.

These changes use the user/independent-review facts: five current catalog DBs
including template0, en_US.UTF-8, source OID10=supabase_admin, and postgres plus
rollback DB non-default ACLs/four items and two settings keys each. The supplied
Library evidence (libfile_85a6fdd43e34819195d5b08bf5b44736 v0,24996 bytes,
SHA256 92a7858ad2c0adf7dc1cfedee455ab0d33bc25b4b324c6daa6d0dc4c867ee7a2)
could not be materialized in this executor because transfer-host DNS failed.
This executor did not read/rehash its ZIP members. No observed current catalog
is converted into an old backup's manifest, data oracle or source baseline.
Actual ACL/setting snapshot digests and backup identities remain missing.

### Extension owner/version gap and minimal public proof plan — not executed

The supplied eight-extension inventory covers postgres only; other DB extension
inventories remain unknown. All seven non-plpgsql source owners are reported as
supabase_admin. PG15 ordinary pg_dump extension creation uses target default
versions and does not emit an extension-owner fixup. Existing CATALOG_SQL still
compares each version/schema/owner/configuration strictly; only unchanged
initdb plpgsql has the prior narrow marker. No additional extension owner is
normalized. Presence of files or successful CREATE EXTENSION is not proof of
native owner/version preservation or extension functionality.

Reuse the existing fixed public two-cluster fixture for one separately approved
seven-extension proof: create one inert source extension owner distinct from
the target task bootstrap, create exactly the seven recorded versions as that
owner, freeze native source hashes and exact version/schema/owner/ACL/config-table
catalogs, then pass the original native pg_dumpall into a fresh target. Existing
offline negative controls retain rejection of owner/version drift; do not start
additional native control runs. Compare the strict original source/target
oracles and precise resource cleanup. Within that same bounded fixture, check
the auxiliary control dependencies and a fixed IF NOT EXISTS no-op against
before/after catalog/ACL hashes, including required role ordering before hooks.
No SQL rewriting, REASSIGN OWNED, owner whitelist, or synthetic result may replace
those original native comparisons.
The separately supplied static research proposes supautils2.9.1 with exactly
seven delegated extensions and privileged_extensions_superuser=supabase_admin,
session-preloaded supautils and shared-preloaded pg_net only. Schema overrides
cannot pin versions. The subsequently supplied read-only image inventory
(libfile_75cfa60265e8819180f78af62ce8e324 v0,24498 bytes,SHA256
3ace3c032ae4efffe9e72a5fcad903d29490f3db23ba3eedf520c3666ab12d92)
reports matching seven control defaults/install chains, supautils2.9.1 and six
C-module path/ELF/hashes; pgjwt is pure SQL. The recorded global before hook and
Vault after hook exist; pg_net/after-create.sql does not exist and must not be
configured. Use only those actually recorded hook paths/bytes. The8.6s read-only
probe's successful cleanup proves no native extension creation or preservation.
Vault catalog/ACL/config-table checks do not establish decryption or key custody.
The separate fixed v3 candidate below implements that proposed arm. The original
v2 profile retains empty shared_preload_libraries; the twelve production modules
are requirement clues, not a target preload list. No container execution is
part of this source delivery.

### Fixed public bound-v3 candidate — offline preparation only

Pure plan: `python -B -m scripts.cloud_backend_fixture --plan-bound-cluster-script`.
The distinct later execution command, for B's existing pinned image cache only,
is `python -B -m scripts.cloud_backend_fixture --run-fixed-public-bound-cluster-fixture`.
Do not substitute the original v2 CLI. No path, SQL, identity, image, credentials,
budget or preload arguments are accepted. This delivery does not execute it,
pull images, change the private pin (`None`), or admit a real backup.
Independent review and the existing bounded external supervisor are required
before B's one native execution; do not auto-run or retry a blocked result.

The one public source initdb identity is now fixed to OID10=supabase_admin;
target remains the distinct compiled cf_restore_222... identity. The source
seed does not create supabase_admin again. This source-only public wiring
does not widen the shared/private/target BOOTSTRAP guard. Before any seed,
the public source proof requires the exact OID/name and three initdb membership
rows, using the existing queries and fixed initdb constants. Its post-seed
recheck is strict. Once the real dump hash exists, the actual source manifest
must verify that same complete baseline through `baseline(source=manifest)`;
capture uses `source=True`. No provisional or invented backup hash is used.
Both clusters use UTF8/libc/en_US.UTF-8 and pg_default. Source postgres and
cf_cluster_two get fixed REVOKE/GRANT/REVOKE database ACLs and two unmistakably
public fake JWT GUC values. Protected metadata must match the exact fixed ACL
and full fake setting digests before it can enter the source manifest.
The manifest binds the actual native script SHA256, OID10/source name and every
non-template0 database's protected metadata. Capture really calls v3
`source=True`, checks the complete role inventory and source initdb proof, and
validates the v3 contract. No setting values or decomposed private diagnostics
are exported. The initial pristine baseline and post-seed recheck remain strict.

Source postgres creates exactly seven non-plpgsql extensions, owner
supabase_admin: pg_graphql1.5.11/graphql, pg_net0.14.0/extensions,
pg_stat_statements1.10/extensions, pgcrypto1.3/extensions, pgjwt0.2.0/extensions,
supabase_vault0.3.1/vault, uuid-ossp1.1/extensions. These fixed schemas match
the independently supplied current inventory; that observation does not attest
an old backup snapshot. Required pgcrypto is
created before pgjwt. Only pg_net is shared-preloaded; supautils is session-
preloaded with exactly that seven-name delegation list and configured owner.
The bootstrap checks the retained SHA256 of the existing image files
`/etc/postgresql-custom/extension-custom-scripts/before-create.sql` and
`/etc/postgresql-custom/extension-custom-scripts/supabase_vault/after-create.sql`.
It neither copies configuration nor changes permissions/mounts. Other hooks
are not synthesized, including the absent pg_net after-create hook.

The public Vault row explicitly supplies all columns, including a fixed nonce,
UUID and timestamps; its fake ciphertext is deliberately not encrypted.
Neither a Vault key helper nor create_secret/update_secret/decryption is called.
The fixed source probe checks the seven owner/version/schema tuples, one exact
configuration row and the public hooks' PostgreSQL/service_role ACL effects,
including grant options. Native schema/data hashes and catalog hashes retain
exact owner, version, schema, ACL, configuration-table and row comparisons.
See the pinned [Vault table/install SQL](https://github.com/supabase/vault/blob/v0.3.1/sql/supabase_vault--0.3.0.sql)
and [supautils creation/delegation implementation](https://github.com/supabase/supautils/blob/v2.9.1/src/privileged_extensions.c).
Catalog transport establishes neither Vault decryption/key custody nor
pg_stat_statements statistics. No network request is enqueued.

The existing unmodified native pg_dumpall command produces the entire script;
no extension SQL, owner fixup or settings rewrite is spliced into it. The source
is fully destroyed before the fresh target is created. Target preparation
creates no roles or extensions; all globals and extensions come from that
original script. After strict v3 restore/oracle comparison, one fixed
IF NOT EXISTS pass runs against already restored extensions; another complete
v3 capture must still equal the original source oracle. Wrong owner, version,
schema, ACL or settings continue to reject. SQL/observer/cleanup errors remain
separate, and JSON output follows owned cleanup.

The original limits apply unchanged:600s total;300s per serial phase including
90s cleanup reserve each;768MiB PG memory;64 PIDs;512MiB soft whole-volume watch;
4GiB free/10000 inodes on each independently watched controller/PGDATA filesystem.
The command cap stays below65536 bytes per stream and decoded script at most
49152 bytes (the base64 cap is tighter at the boundary); startup observation
stays64KiB combined/4KiB redacted export. No greater resource allowance or
Windows-host-capacity claim follows from adding extensions. Locale availability,
native SQL/hook behavior, dump fit, timing/PGDATA fit, original native restore
and precise cleanup still require B's one native result. Offline tests cannot
prove them or real-backup coverage.

The independently supplied first a0a02100 native attempt ended after22.490s at
source_extensions/cluster_fixture_seed_failed, before source dump or target,
with cleanup complete and no reported OOM/timeout (Library
libfile_7039f77ed6d081918648c9b9cdd5d47b v0,34405 bytes,SHA256
a5fb031eb751587b96876e935646e2da0950c6fbf9f3c87c05bf1e273101d74f).
This executor has not downloaded that evidence. Seed index3 contains seven
CREATE EXTENSION statements followed by the public Vault INSERT; the old
helper discarded psql output, so no original SQLSTATE/failed statement has been
established. The startup message about a missing supabase_admin database is
not attributed as its cause.

Static review does establish a prerequisite defect: PG15.8 checks an explicitly
specified schema with `get_namespace_oid(schemaName,false)` before processing
the control file's automatic schema creation. See the pinned
[extension implementation](https://github.com/postgres/postgres/blob/REL_15_8/src/backend/commands/extension.c#L1401).
The source seed now explicitly creates graphql and vault, owner supabase_admin,
alongside extensions, before the unchanged seven-extension batch. The fixed
global before hook returns when CASCADE is absent and cannot supply those
schemas. This is a source-backed missing prerequisite fix, not a claim that the
original native SQLSTATE was captured. Target still restores the unmodified
native dump and creates no extensions or schemas during preparation.

Fixed public seed failures now retain seed_index/database/returncode and
separate sanitized stderr/stdout, at most4096 combined text bytes. The record
is attached before cleanup; truncation or diagnostic formatting failure cannot
replace primary_error or prevent cleanup_error reporting. Only the public
fixture classes and exact compiled SQL/database/index combinations are allowed,
before any file/process IO. That public-only command overrides VERBOSITY to
default while keeping ECHO=none, SHOW_CONTEXT=never and ON_ERROR_STOP=1;
stderr therefore retains bounded default error text and psql's source line,
when available. Private/shared clients keep VERBOSITY=sqlstate and collect no
such output. Existing client output caps, timeouts, ownership, privileges,
preloads and resource/cleanup limits are unchanged. This source delivery runs
only new offline diagnostic checks; B's later one directed native run remains
separate and is not automatically started here.

The independently reported8318f1c0 native run reached target restore after
successful seven-extension source seed and a16084-byte dump, then rejected at
cluster_independent_oracle_mismatch after76.92s. Reported cleanup covered four
containers, two volumes, two directories and328 process identities. Independent
review confirms exact_oracle_difference_retained=false in the existing evidence
(Library libfile_f5d60767794c8191a5b598f37d81235f v0). This executor read its
97338-byte ZIP metadata, but standard materialization failed; it did not read
or rehash the ZIP. No particular oracle field or owner/ACL/hash-definition defect
is established by that evidence, and none is repaired or normalized here.

The loss is in the bound branch of cluster.restore: it captures observed,
compares it strictly and raises the generic mismatch without retaining observed.
That branch rejects oracle_diagnostics, capture rejects decomposed details,
and the public formatter previously accepted only v2. The fixed public run now
implements a bounded observer of the same capture's v3 result. It retains only
the already protected oracle projection, with digested globals/catalogs and
protected settings/ACL metadata; it accepts neither raw details nor an unrelated
DB scope. The64KiB internal observation cap adds no query, container, parser,
input parameter or native execution. Private run classes implement no observer;
their existing details/callback prohibitions remain intact.

On a strict mismatch, the public controller compares the saved source and target
projections before cleanup. oracle_diff retains at most16 differences/4096 total
JSON bytes, with fixed field paths, kinds/types and expected_sha256/actual_sha256.
Original oracle digest fields are preserved as digest strings; other differing
projected values are hashed, including comments, role names and counts. No
setting value, role configuration, comment text or arbitrary key is exported.
Oversize/unavailable observation or failed formatting records unavailable;
primary mismatch and independent cleanup reporting remain unchanged. Source
SQL, target SQL, role/ACL/extension acceptance, normalization, oracle digest
definitions, private pin, startup/preload settings and resource limits are
unchanged. This delivery contains offline diff/observer/failure tests only;
no new native run is performed or automatically requested.

Before the next separately reviewed native run, the same public observer also
receives a copy of each existing CATALOG_SQL result from that capture. It adds
catalog_details only to the diagnostic copy, never to the strict oracle. The
fixed seven extension names map to typed version/owner/schema/relocatable fields;
fixed schemas map to owner and ACL summary; default ACLs retain typed owner,
schema and object type plus ACL summary. The name/value allowlists contain only
the compiled seven extensions, fixed fixture schemas/roles, recorded versions
and the initdb baseline marker. Unknown names/values become unknown plus a
digest. ACL, extension condition and configuration-table contents are never
printed: only null state, count and exact digest are retained. Settings, role
configuration and comments are not part of this catalog projection.

The diff now includes literal expected/actual values only from those fixed
nonsecret allowlists and bounded boolean/count fields under catalog_details.
For example, an owner difference can identify
`/databases/postgres/catalog_details/extensions/pgcrypto/owner/value`, with
supabase_admin versus the compiled target role. ACL/condition differences identify
the exact corresponding summary field. Unknown names never enter paths or
output as plaintext. Collection inputs cap at128 rows; the combined observer
input and final diagnostic observation retain the64KiB bound. Identical subtrees
are skipped using the existing canonical digest so they do not exhaust the
unchanged512-visit budget. The16-difference/4096-byte output limits remain.
No SQL, native hash, acceptance comparison, normalization, query count, private
observer, resource limit or cleanup policy changes. Projection/formatting failure
still cannot hide primary or cleanup errors. The original native mismatch is
not retrospectively identified; this delivery performs offline tests only.

The independently reviewed b57a1086 native result now identifies exactly three
postgres differences: nondefault database ACL became NULL, settings keys became
empty and the settings digest changed; no extension/schema diff was reported.
That76.104s attempt cleaned four containers, two volumes, two directories and328
process identities (Library libfile_d29acf1de84881918af51848b84aae76 v0,
129321 bytes,SHA256 feab51c6dcab887c61685fe1e9b70bcdff6c90f409a71d0b82f62708d97c3212).
The old raw dump was not retained. The cause is established from the fixed argv,
these three differences and the exact PG15.8 implementation, not a claim to
have read the missing script: [dumpDatabases](https://github.com/postgres/postgres/blob/REL_15_8/src/bin/pg_dump/pg_dumpall.c)
uses no createDB mode for postgres/template1 unless --clean is requested;
[the archiver](https://github.com/postgres/postgres/blob/REL_15_8/src/bin/pg_dump/pg_backup_archiver.c)
then omits DATABASE PROPERTIES and database ACL entries. Ordinary application
DBs already use --create, explaining why their metadata did not fail.

Only the fixed public v3 producer now requests native `--clean --if-exists`.
The complete resulting pg_dumpall stream remains byte-for-byte intact. Its
command fingerprint is distinct from the unchanged v2 command. No ACL/settings
repair SQL, TOC filtering, oracle normalization or relaxed comparison is added.
The proposed TOC workaround is not used: PG15.8 handles DATABASE/PROPERTIES
according to createDB before the use-list filter.

Both fixed public v3 startups now set pg_net.database_name=cf_cluster_one and
read it back exactly. [pg_net0.14.0](https://github.com/supabase/pg_net/blob/v0.14.0/src/worker.c)
otherwise connects its shared worker to postgres even before CREATE EXTENSION.
Using the compiled existing application DB keeps it away from postgres/template1
recreation. No maintenance DB, extra container, backend termination, permission
change or new preload library is introduced. Source cf_cluster_one has no
pg_net extension; this does not qualify network request execution.

The original restore client still initially connects to postgres. Native PG15.8
emits application DB drops at the start, when the pristine target has none;
template1 is restored first while the client is in postgres. It then creates
cf_cluster_one, creates/connects cf_cluster_two, and finally recreates postgres
while the client is in cf_cluster_two. The worker cannot connect to the absent
cf_cluster_one before its initial drop; once that DB is created, it is not
dropped again. Native pg_dump handles template1's template flag itself.
The existing full before/after initdb baseline and source/target oracles remain
mandatory. DB recreation, worker startup/retry behavior, baseline equality,
dump size and timing still need the next reviewed native result; none is
claimed from offline tests. All resource/cleanup limits remain unchanged.

This corrects future fixed-public native export. Historical no-clean plain
backups that omitted these properties still lack that data; current live ACLs
or settings cannot stand in for an old backup snapshot. Private admission stays
None and is not opened by the public producer/startup change.
