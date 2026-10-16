# Bounded component restore through the retained helper

2026-10-04 preparation. `scripts/phase9_local_dump_restore.py` now implements
optional globals, multiple databases, sequence and file restoration **inside its
existing same-host diagnostic**. The default one-DB and loopback application
routes remain unchanged. The first parent-approved
[native component attempt](../../docs/rehearsal/components-native-attempt-20261004/README.md)
failed before the first restore with cleanup passed. The executor catalog query
has since been repaired and real local PostgreSQL17 SQL/client tests passed;
[repair evidence and the disabled replacement candidate](../../docs/rehearsal/components-sql-repair-20261004/README.md)
explain exact diagnostics, case isolation and the remaining Supabase15/container
qualification. These local tests do not qualify component files, production
recovery or application startup. Original receipts remain unchanged; no retry
or CI activation is authorized by this preparation.
The subsequently approved [replacement native attempt](../../docs/rehearsal/components-repaired-native-attempt-20261004/README.md)
collected all three cases, but each stopped at first-DB pg_restore exit1 on a
missing `graphql_public.graphql` ACL target. Owned cleanup passed; secondary
corruption/late-drift probes and files/final DB oracles were not reached. No
completed component restore or retry authority is derived from that attempt.
The [clean-source offline proposal](../../docs/rehearsal/components-template0-proposal-20261004/README.md)
binds the exact public image bootstrap layer and reproduces an extension-member
FUNCTION ACL gap with an actual PG17 surrogate. It creates both synthetic source
DBs from template0 and retains full owner/ACL/security oracles. Its native lane
remains disabled; actual Supabase15 extension membership/TOC reconciliation and
production extension coverage remain separate requirements.
Its parent-approved source was not activated: pre-activation review found a
positive file-check bookkeeping omission and missing TOC capture. The
[bounded receipt/TOC repair](../../docs/rehearsal/components-toc-repair-20261004/README.md)
names the positive checks and retains native public bootstrap/fixture TOC
summaries. Activation requires an updated exact source/tree acceptance.
The separately authorized [template0 native attempt](../../docs/rehearsal/components-template0-native-attempt-20261004/README.md)
then completed the component command successfully, but failed receipt validation:
`source_template0_baseline` violated the letters/underscore journal contract.
No artifact was uploaded; actual catalog/TOC and detailed cleanup values were
not recovered. The archive separates checked control-flow inferences from
unavailable receipt values. The label is repaired offline with a producer-label
regression; that attempt's pipeline/evidence acceptance remains blocked and no
retry is granted by its archive.
After separate exact-source/ref rebinding, the [native delivery attempt](../../docs/rehearsal/components-delivery-native-attempt-20261004/README.md)
passed all three synthetic cases, strict receipt validation and actual artifact
preservation/upload/download. Its original55,149byte receipt records two DBs,
six file members, sequence replay and final oracles, both expected failures and
owned cleanup. Actual pinned-image bootstrap catalog and three bounded TOC
summaries are available for this run. Independent digest/byte/source/tree/step
readback accepts this synthetic component route. Real production extension and
coverage mapping, host resource fit, offhost custody and application startup
remain unqualified. Its single activation is consumed; preparation stays disabled.

The [existing175MB object resource worksheet](SINGLE_DB_RESOURCE_PLAN.md)
separates decoded/heap/WAL/index/temp peaks and the minimal future owner actions.
It performs no transfer or restore and supplies no execution authority.

Evaluate one real isolated single-DB restore on Lighthouse first with fresh
scope-specific capacity evidence. Neither a second host nor15GiB root free is a
single-DB requirement. Admit the larger component scope only when measured
PGDATA/file sizes, production reserves and its exact plan-bound budget fit. If
the bounded scope fails, record the actual deficit and consider another already
available target. Full ten-service startup uses synthetic/sanitized data in
existing cloud CI; real archives stay local or in the approved private destination.

## Accepted private inputs and resource accounting

Keep the existing fixed root-owned0700 state directory
`/var/lib/costflow-ops/same-host-recovery` and its durable shared lock/attempt
ledger. The owner supplies existing administrative authority and artifacts; this
task creates no grants, keys, accounts or storage. All plan, coverage, SQL, dumps,
sequence JSON and uncompressed tar artifacts are owner0600 regular single-link
files outside Git/CI. Component reads use no-follow bound descriptors across the
full ancestor chain, verify identities, exact bytes and SHA256 and reject drift.
Private artifact paths contain ASCII letters/digits, `_`, `.`, `/` and `-` only.

The existing fresh≤5minute precheck and container/image/startup/decoded-source
bindings still apply. A component operation changes the budget schema to
`costflow.same_host_components_budget.v1` and adds exactly
`components_plan_sha256`; this must equal the accepted plan hash. A single-DB
budget cannot authorize component mode. Preserve all existing fields and require:

- 1CPU,512–1024MiB RAM/no swap,256PIDs, PGDATA tmpfs128–512MiB;
- production and helper reserves, with helper≥128MiB, plus the container limit
  covered by fresh MemAvailable; CPU/load and source dump costs remain accepted
  operational decisions, not inferred from these limits;
- file tmpfs1–128MiB; PGDATA+file tmpfs+48MiB≤container RAM−256MiB;
- measured restored PGDATA+WAL/index/temp peak≤PGDATA tmpfs; complete expanded
  file bytes≤both the accepted limit and file tmpfs;
- measured **additional** root peak≥decoded primary bytes+20MiB, covering the
  bounded16MiB stdin spool and receipts/output. Account other staged artifacts,
  decode, image layers and production growth at every concurrent stage; resident
  bytes already affect observed free space and must not be double-counted;
- positive production filesystem reserves and live swap floor; the retained
  helper verifies its root/Docker/state/dump filesystem binding and aborts drift;
- ≤300second whole-stage and intrinsic container lifetime, TERM/KILL5second grace.

These are the implemented diagnostic route's limits, not a production PGDATA
size policy. Its512MiB ceiling and the native fixture's256MiB tmpfs must not
be copied into a production acceptance rule. Derive real PGDATA/WAL/index/temp,
file and concurrent-stage peaks from fresh measurements. A larger measured
scope needs a reviewed capacity/path adjustment through the existing helper;
this preparation does not widen that route or force a second host from a test
ceiling alone.

No network, ports, production mounts, pull, restart or container logs are enabled.
Root is read-only; PGDATA/custom/default state and `/recovery` are bounded tmpfs.
Image-declared mounts and actual HostConfig limits must match the accepted
isolation contract. No parallel containers or application startup are added.

## Closed component plan

`costflow.restore_components.v1` contains these exact fields. A descriptor below
means `{path,sha256,bytes}`; hashes use lowercase64hex. Artifacts must actually
match, beyond coverage record assertions. Derive this plan from the four existing
discovery bundles and reviewed target adaptation, not a new operator framework.
The synthetic fixture in `tests/test_same_host_restore_diagnostic.py` provides a
complete executable example, including coordinated sequence artifacts.

| Field | Required value |
| --- | --- |
| `schema` | `costflow.restore_components.v1` |
| `coverage` | `{path,sha256}` for the complete reviewed coverage record; validated from the same securely read bytes. |
| `source_fingerprint_sha256`, `canonical_snapshot_sha256`, `business_manifest_sha256` | Exact source and independent BUSINESS bindings; the primary dump/DB image also match the diagnostic budget and coverage. |
| `globals` | `{raw,reconciled_sql,oracle}`. `raw` is the complete coverage-bound captured globals descriptor; preserved and hashed, never blindly executed. `reconciled_sql` is privately reviewed bootstrap-compatible role SQL. |
| `databases` | Exact discovered coverage DB set, at most16. Each value is `{target,dump,metadata_sql,oracle,sequence_values}`. Target is a unique `costflow_restore_` name followed by1–40 lowercase alphanumeric/underscore characters. Dump is a full custom PGDMP artifact≤4GiB. Metadata SQL maps source database settings/owner/ACL to `{target_database}`. `sequence_values` is null for maintenance capture without a separate sequence artifact, or its descriptor; mandatory and coverage-bound for coordinated capture. |
| Each `oracle` | `{sql,expected_stdout_sha256,source_sha256}`. Reviewed SELECT/WITH/SHOW SQL≤64KiB, executed in a read-only transaction; actual exact stdout must match independently captured expected bytes. The primary source hash equals the BUSINESS manifest. In coordinated mode each DB source hash also equals its captured snapshot oracle artifact. Maintenance-mode additional DB/global oracle provenance needs explicit independent review. Normalize mapped target names in reviewed source/target oracle SQL. |
| `archives` | Exact `{files,configuration,attachments}` descriptors, each plain uncompressed tar≤16MiB with regular files/directories only; no symlinks/hardlinks/devices/sparse/PAX/extended headers, traversal, duplicate/path collisions or setuid/setgid/sticky bits. At most512 members per archive and depth16. A reviewed absence can use a valid empty tar plus its independent absence inventory. |
| `file_inventory` | Exact sorted `(component,name)` list of all tar members: `{component,name,directory,bytes,sha256,mode,uid,gid}`. Directory hash is SHA256 of empty bytes and size0. Numeric mode is0–0777; UID/GID0–2^31−1. Total expanded payload≤32MiB and accepted `maximum_expanded_file_bytes`. Implicit parent directories are root:root0700. |
| `file_tmpfs_mib`, `maximum_expanded_file_bytes`, `restored_pgdata_peak_bytes` | Positive file tmpfs, nonnegative expanded bound and positive independently measured PGDATA peak, within the combined budget above. A compressed dump size is not a restored size estimate. |
| `independent_oracles` | Exactly `true`, backed by actual source capture. |
| `bootstrap_mapping_review_sha256`, `target_adaptation_sha256` | Accepted review identities for fresh-image role/settings/database/file mappings. These are assertions until private owner readback. |

Sequence JSON has exact fields `{schema,database,sequences}` with
`schema=costflow.fenced_sequence_values.v1`; each row has
`{schema,name,last_value,is_called}`. Schema/name are unique ASCII identifiers
of≤63characters, value is a signed64bit integer,
`is_called` is boolean, at most512 sequences per database. Values and replay policy
must match the [coordinated capture epoch](../../docs/RESTORE_PORTABILITY_PREPARATION.md#bounded-consistent-coverage).

Reconciled SQL supports role create/alter/grant/revoke/comments and narrowly
mapped database owner/settings/ACL/comments; no psql commands, block comments,
changes to bootstrap executor `supabase_admin` or CURRENT_USER/CURRENT_ROLE/SESSION_USER
aliases. Explicitly naming `supabase_admin` as database owner/ACL recipient is
allowed to preserve Supabase ownership; altering that role is blocked.
Semicolon-containing strings are unsupported by this narrow parser.
Raw globals, tablespace creation/relocation, symlinks/extended metadata, new
credentials and startup scripts are not silently adapted. Privately review
required source features; unsupported ones block this bounded route. Restored
dump SQL is trusted source executable code and must be part of that review.

## Execution order and terminal readback

After preflight and live isolation checks the helper fingerprints the bootstrap
executor, applies reconciled globals and verifies the independent globals oracle.
For each database serially it verifies the host artifact **and mounted inode's
size/hash**, creates a new template0 DB (collision fails, no drop/reuse), restores
owners/ACLs without filters, applies reviewed database metadata, rechecks the
executor, replays fenced sequence values and verifies sequence and independent
DB readback. Both host and mounted dump content are rechecked afterward.

Only then it stages archives under `/recovery/files`, `/recovery/configuration`
and `/recovery/attachments`, using fixed positional shell arguments and bounded
stdin. It verifies every file's mode/owner/size/hash, the exact complete tree
including implicit parents, and final metadata/content. It rechecks source
artifacts, executor, global oracle, every DB oracle and sequence at the final
checkpoint. It never starts Auth/Supavisor, activates restored secrets/config,
runs migrations or retention, or maps staged files onto production paths.

The component status reports counts/hashes and
`components_restored_and_oracles_matched`; `complete_recovery_qualified=false`
and `application_restore_qualified=false` remain explicit. The reviewed oracles
must cover actual owner/ACL/RLS/content/extensions/settings/migration facts;
dummy SQL or aggregate counts alone do not qualify recovery. Service integration,
key usability and real source size/behavior remain independent live layers.

Under a later separately accepted operation, the existing root administrator can
run this exact helper route with private inputs and an unused output filename:

```bash
python -B scripts/phase9_local_dump_restore.py --same-host-diagnostic \
  --dump "$PRIVATE_DECODED_PRIMARY_DUMP" \
  --budget-json "$PRIVATE_COMPONENT_BUDGET" \
  --expected-budget-sha256 "$ACCEPTED_COMPONENT_BUDGET_SHA256" \
  --precheck-json "$FRESH_PRIVATE_PRECHECK" \
  --restore-components "$PRIVATE_COMPONENT_PLAN" \
  --expected-restore-components-sha256 "$ACCEPTED_COMPONENT_PLAN_SHA256" \
  --json-out "$UNUSED_PRIVATE_RECEIPT"
```

This plans without Docker; adding `--apply` under that operation executes. Budget
and precheck must reside in the fixed state directory for execution. Each accepted
budget reserves one durable attempt before container creation; do not reset it.

Any restore/oracle/capacity/deadline failure stops later stages. Cleanup rechecks
exact image/run/dump/container ownership before removal, then requires owned
container absence for component mode. Unknown identity prevents removal and
reports a blocked terminal. Intrinsic expiry still stops a container after
controller loss; stopped metadata may remain. The retained `--same-host-cleanup`
route accepts the new budget variant, binds its component plan to the unfinished
reservation, verifies owned identity/removal/absence, and preserves component
source files. Use its optional decoded removal only for the explicitly reviewed
owned primary path. No blanket deletion or consumed-ledger reuse is added.

Follow [OWNER_RECOVERY_SETUP.md](OWNER_RECOVERY_SETUP.md) for synthetic CI startup,
exact Auth/pooler migration gates, current deployment and maintenance rollback.
Do not treat disposable diagnostic success as a production cutover approval.

## Repository-managed independent component profile

The separately named `restore_component` profile and
[component notes](../../.devcontainer/restore-component/README.md) expose the
already-reviewed isolated helper through `scripts/cloud_dev.py`, defaulting to
plan only. `tests/restore_component_harness/` retains the original fixture,
runner and component algorithms with explicit external path bindings.
Its local synthetic plan is not `costflow.restore_components.v1`, and its
`same_host_entry_admitted`/`full_restore_qualification` stay false. Do not feed
its historical receipts or synthetic coverage into the formal root entry.
The original root/instance/storage, fresh precheck, durable lock/attempt,
startup/tool-layout, supervised cleanup and complete coverage gates remain
unchanged. The15min disabled workflow is not automatically compatible with
the1200+60s component budget. Clean-environment execution and any later CI
activation require separately bound source, runtime and actual results.
