# Actual synthetic service startup, 2026-10-05

Eight of the ten canonical service names reached a real running process across
two serial phases on the existing cloud development Docker daemon. The support
database was the already cached **ordinary PostgreSQL15.8**, not the requested
Supabase image. This is partial startup evidence, not an accepted ten-container
Compose stack, production recovery, deployment or rollback.

Source is `95fda64de9e06ddd31be23edcf09319dee42740a`, tree
`b95947a2c40e6131159b4c882e0fb7982ac72009`. The checked-in
[ten-service reference](../../../deployment/server-reference/runtime.reference.json),
retained vendor files, three existing Dockerfiles and
[health/bootstrap evidence](../compose-health-bootstrap-20261005/README.md)
supplied the service definitions. No replacement service, stub, backup framework,
product PR push, CI activation or production-host operation was used.

## Actual service results

| Canonical service | Observed terminal | Limit of this result |
| --- | --- | --- |
| db | Official `supabase/postgres:15.8.1.085` pull failed while registering a layer: `no space left on device`. | Exact Supabase DB startup remains blocked. Ordinary PG15.8 was explicitly a synthetic support DB. |
| auth | Exact GoTrue2.189 image, native health probe, 69 Auth migration rows. | Fresh synthetic roles/schema only; no real users or production metadata. |
| rest | Exact PostgREST14.12 image and `/bin/postgrest --ready` passed with the admin listener enabled. | Native readiness; no complete business/RLS acceptance. |
| kong | Exact Kong3.9.1 image and `kong health` passed. Gateway Auth health and Business strict readiness both returned200. | Narrow Auth/REST/Business routes; no public ports, TLS edge, Admin or AI forwarding qualification. |
| supavisor | Exact Supavisor2.9.5 image ran migrate→retained tenant eval→server; native health passed, one synthetic tenant and five metadata tables read back. | Separate serial phase, not simultaneous ten-service startup or pooler client acceptance. |
| business_api | Real repository build; `/health` and `/ready` passed with the production-mode database checks enabled against the synthetic target. | Restricted synthetic DB and startup/readiness only; not production mode/environment parity. |
| ai_gateway | Real repository build; both Uvicorn workers completed startup, health passed, five tables present, provider-secret table empty. | No AI-provider requests, billing, real credentials or complete authenticated workflow. |
| projection_job_executor | Real shipping loop, two DB connections, three bootstrap jobs succeeded. | Project-rollup job failed with `flow projection output is unavailable`; this fixture has no accepted flow output. Full projection completion stays unqualified. |
| diagnostics_retention | Real `--apply --loop --target staging` scheduler; one old synthetic record deleted, current record retained, success/deleted1 audit independently read back. | The approved synthetic fixture only. No production retention authority or data. |
| admin_service | Existing Dockerfile actually attempted; its fixed Tsinghua index received proxy CONNECT403. | No image/process qualification; index and denied route were not replaced. |

The API/worker DB reused `baseline_declarations`, canonical UUID session mode,
the retained CI fixture and `_apply_migrations` from existing repository code.
It had 74 ledger rows for013–086, UUID session/user columns and measured PGDATA
79,444,228bytes. No synthetic ledger was applied to a restored or production DB.

[startup.evidence.json](startup.evidence.json) binds exact image IDs/digests,
runtime versions, service outcomes, cleanup, deadline tests and private evidence
hashes. Local Business/AI images have immutable config IDs and **no registry
RepoDigest**. They are not promoted production images.

## Minimal development configuration corrections

These are private synthetic target/build adaptations. Production Dockerfiles,
the canonical reference and its fail-closed flags were not weakened.

1. Export only tracked source from the exact commit, hash the archive and retain
   the original directory modes. Python tar's `data` filter left directories0700
   under this private umask; copying those directories into an image prevented
   non-root Business imports. Restoring the archive's0755 directory modes fixed
   the real import. The private parent stayed0700; source contents did not change.
2. The fresh ordinary-PG Auth role needed `search_path=auth,public` and an owned
   `auth` schema. `GOTRUE_DB_NAMESPACE=auth` was explicit. This only fills missing
   synthetic bootstrap state; it is not a migration over existing data.
3. Bind a readable copy of the retained Kong entrypoint. Put `KONG_PREFIX` and
   declarative output under writable `/tmp`. Mounting tmpfs over
   `/usr/local/kong` hid image libraries, including `libada.so`. Preserve the
   vendor YAML's double quoting while selecting Auth/REST service blocks; YAML
   reserialization changed quoting around `$LUA_AUTH_EXPR` and broke actual
   substituted YAML. Business's retained route snippet was appended unchanged.
4. Docker build RUN initially lacked the cloud daemon's existing proxy route.
   Explicit build arguments reused that same proxy; no new route, DNS/hosts or
   daemon change was made. Admin's ensuing403 was terminal. Business/AI kept
   PyPI and certificate verification, using only the existing public system CA
   bundle. No trusted-host flag, TLS disable or private key was used.
5. [Business](business.build-adaptation.patch) and
   [AI](ai.build-adaptation.patch) record the small build recipe adaptations:
   resolve the already pulled Python base to its digest and COPY/use the public
   CA for pip. Source and dependency requirements were retained. The CA bytes
   remain private environment evidence, not a new repository trust root.

Actual container Python versions were3.13.16 and3.12.15; floating/transitive
dependencies therefore remain a release reproducibility gap. The saved
e7a82530 checkpoint and existing Python3.13.7 environment were preserved.

The archive excludes exports, `data`, `inputs`, logs, browser profiles and
untracked files. A bounded credential-pattern scan found the already checked-in
**public client anon JWT default** in `costflow/services/cloud.py`; no value is
published here. Runtime Auth/API/AI keys were newly generated synthetic keys,
and the internal network prevented production/provider egress. This does not
attest that every source byte is secret-free or qualify images for publication.

## Resource and lifecycle evidence

The daemon was Docker28.4.0 with **vfs**, an existing16GiB cgroup and4CPU quota.
No containers/volumes existed at the start. Runtime containers used exact cached
image IDs, internal or `none` networking, no host ports, numeric users, read-only
roots, cap-drop ALL, no-new-privileges, bounded tmpfs, equal memory/swap caps,
bounded PID/CPU/log limits, no restart and explicit stop/identity/absence checks.

The vendor phase caps summed to1920MiB/3.25CPU; the application phase caps summed
to2944MiB/4CPU. Builds were serial, limited to1GiB/1CPU with600s deadlines.
Startup controls had a240s whole-stage alarm and20s operator stop grace. Fresh
application admission accounted for the cgroup and conservatively reclaimable
file cache, not host MemAvailable alone. These samples do not establish4GB
Lighthouse capacity or a production performance budget.

The initial10GiB added-disk forecast **underestimated vfs expansion and image
clones**. The official PG pull failed for space; initial acquisition/disk reserve
guard qualification is therefore false. Later successful vendor/application
samples had9,602,355,200 /12,503,478,272bytes free, above the8GiB reserve. The
Supavisor image was removed by exact owned identity before application builds.
Do not reuse these forecasts as full-stack admission. Budget expanded layers,
container clones, each tmpfs, staged archives and rollback identities first.

The original BusyBox deadline also failed a real process probe: BusyBox execs
the payload as PID1, where ordinary Python's default TERM action was ignored.
**The prior service runs'360s intrinsic deadline is unqualified**; those runs
were operator-stopped and positively cleaned. Do not copy that wrapper.

A corrected standard shell retains PID1 while timeout controls a child:

```sh
/deadline/ld-musl-x86_64.so.1 /deadline/busybox sh -c '
  /deadline/ld-musl-x86_64.so.1 /deadline/busybox timeout -s TERM -k 5 360 "$@"
  result=$?
  exit "$result"
' -- <real-service-argv>
```

The helper binaries were copied/hash-bound from the already acquired public
GoTrue image. Actual two-second tests, after the launching controller exited,
proved ordinary Python exit143 and a TERM-ignoring child KILL/exit137. The latter
used Docker `--rm`; daemon die/destroy events and exact absence proved automatic
container removal. The test KILL grace was1s. This is the helper's real process
boundary, not a rerun/qualification of all service lifetimes. Any later ephemeral
target must apply the corrected wrapper, automatic removal and fresh identity
readback; persistent ten-service Compose deadlines remain a separate gate.

Cleanup used a literal owned-ID manifest, no prune or Docker filesystem deletion.
Final containers/volumes were empty; the original three networks and five image
IDs were unchanged. Thirty build image IDs plus five other new images were
removed explicitly or as owned parents; Supavisor had already been removed.
Final root free was21,959,839,744bytes. Incomplete PG pull layers cannot be
precisely enumerated, so acquisition cleanup completeness remains unverified.
Private raw output expires2026-10-12 and is owner0700/files0600; synthetic
credentials, env files, CA, SQL data and dumps are not committed or uploaded.

## Remaining exact work

- Resolve the **existing environment's** Supabase-PG vfs acquisition capacity
  and Admin index denial through an authorized path. Do not retry a forbidden
  route, change the Admin index as a bypass, add paid resources or use a substitute
  image to claim these services passed.
- Supply a real synthetic flow-output fixture through the retained projection
  path before claiming complete project rollups. Preserve the observed failure.
- Finish the full ten-service metadata/admission and apply/prove the corrected
  lifetime/cleanup controls. The offline compiler still requires complete image
  sets and its reviewed target roots; it accepts neither these local build IDs as
  registry digests nor incomplete startup assertions. No phase hash was invented.
- Retain the existing real-source backup coverage/oracle, current+rollback image,
  migration, encrypted destination/custody and production deployment gates. This
  rehearsal provides no server grant or production-data qualification.

No full product gate was rerun: this delivery changes evidence/runbook links
only, with real Docker/build/SQL checks for the newly authorized startup scope.
