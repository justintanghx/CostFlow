# Private offline staging definition and minimum resource plan

The retained `server_rebuild_reference.py` now resolves reviewed metadata into
actual Docker Compose JSON for the canonical ten services. It validates and
writes a file only; there is no `--apply`, Docker/subprocess/network call, target
file read, environment-value read or credential generation in the tool.
`ready=false`, `execution_supported=false`, `production_parity=unverified` and
`external_assertions_verified=false` remain explicit. This is a reconstructable
target definition conditional on supplied facts, not qualified recovery execution.
Actual [run37198736182](../../docs/rehearsal/components-delivery-native-attempt-20261004/README.md)
has since qualified synthetic two-DB/six-file components and receipt delivery;
that run is retained without repetition. The [backup terminal repair](BACKUP_TERMINAL.md)
closes a separate script false-success gap. Neither accepts real source data,
ten-service startup, container migrations or the external staging assertions.

Subsequent [actual synthetic startup](../../docs/rehearsal/synthetic-staging-startup-20261005/README.md)
on the existing cloud Docker daemon reached eight canonical service processes
across serial phases, using ordinary PG15.8 as an explicitly different support
DB. Exact Supabase PG acquisition failed for vfs disk space and Admin's fixed
index was denied. The record includes real health/strict readiness, Auth/pooler
migrations, retention readback, partial projection results, build adaptations
and exact cleanup. It also preserves failed disk/deadline forecasts: a corrected
shell/timeout helper passed separate native probes, but the earlier service
lifetimes and full ten-service Compose target remain unqualified. Compiler
flags and admission requirements below are unchanged.

Use the existing Python3.13.7 environment. In an existing private0700 directory
**outside this checkout**, derive an intentionally incomplete binding:

```bash
umask 077
python -B scripts/server_rebuild_reference.py --staging-template > "$PRIVATE_BINDING"
```

The template derives eight image inputs, ten services, minimum environment-name
inventories, mount inputs and declared RO/RW access from `runtime.reference.json`. Unknown identity,
argv, target paths, resource measurements and approval fields are null and
fail validation. Synthetic checks use the existing source-derived test fixture,
with explicit stubs for unknown commands; no owner form is needed. For a real
target, reuse repository facts and supply only the active-source/target delta
from the four discovery bundles. Keep effective secrets in
existing target-specific private env/config files, never in this metadata.

The closed `costflow.staging_resolution.v1` record requires:

| Field | Contract |
| --- | --- |
| `reference_sha256` | Exact canonical reference-file bytes; every referenced repository/vendor artifact is validated first. |
| `target` | `environment=staging`, `existing_nonproduction_host=true`, distinct source/target64-hex fingerprints, ID `costflow-staging-` plus8–40 lowercase alphanumeric/hyphen characters. Root exactly `/srv/costflow-staging/<id>` or `/var/lib/costflow-staging/<id>`. This is an attestation, not independent proof of isolation. |
| `startup` | Scope `database`, `application` or `retention`, exact target fingerprint and reference hash, and a closed map of accepted phase evidence hashes. `database` requires only `preflight` and renders only DB. `application` additionally requires `database_restore_or_empty_init_accepted`, `application_schema_accepted` and `pooler_metadata_accepted`, and omits retention. `retention` additionally requires `retention_policy_approved`. Unknown, missing, extra or hashless phases block rendering. These supplied assertions are not independently verified by the compiler. |
| `images` | Exactly the eight canonical input names, each with immutable `repository@sha256:<64hex>`, captured `sha256:<64hex>` image ID and `linux/amd64`. All ten services use those references; Business/Projection/Retention share one image. A future authorized live inspect must compare cached ID/platform/RepoDigest and source/dependency provenance. `pull_policy=never` is not a cache proof. |
| `services` | Exactly ten names, explicit effective entrypoint/command arrays with canonical argv SHA, numeric UID:GID, root-read-only flag, target env-file path/hash/full unique name inventory and `target_only=true`. Required env names cannot vanish; non-ASCII, NUL and line breaks in argv are rejected. Hash **effective container argv**, with single `$` shell substitutions, as UTF-8 JSON `{command,entrypoint}` with sorted keys and separators `,` and `:`. The compiler doubles each `$` only in Compose output, preserving container-shell substitution and preventing caller-env interpolation. Do not supply already-escaped Compose argv or embed passwords/DSNs/tokens. Empty array clears that image default; capture actual effective arrays. |
| `mounts` | Explicit private target source, absolute container destination and read-only flag; all canonical input labels required, no duplicate minimum input. Fixed destinations remain exact; declared read-only mounts stay RO and declared read-write mounts stay RW. PGDATA and PostgreSQL custom paths therefore cannot silently become read-only. Reviewed additional mounts use `input=captured_extra`. Bind sources and env-file locators must be descendants of target root without traversal. `/proc`, `/sys`, `/dev`, `/var/run`, `/run` destinations are rejected; host source paths are rejected. Future live readback must prove no symlinks, sockets/devices, shared production paths or unreviewed mount content. |
| `limits` | Each service: memory32–8192MiB, CPU1–16000millicores, PIDs16–1024, stop grace1–120s and measured writable peak0–2^50bytes. Writable root **or any RW bind** requires a positive peak. Syntax ranges are not recommended service capacities. No service cap is derived from a guessed production tag. |
| `healthcheck` | Eight services require explicit `CMD` argv, a reviewed probe-evidence hash, interval1–60s, timeout1–10s not exceeding the interval, start period0–120s and retries1–10. Template candidates reuse five vendor probes and derive three Python stdlib loopback HTTP probes from known endpoint/port facts; they remain unverified until tested in the selected image/target. Projection and retention require `null` and render `disable:true`; durable worker/policy readback is a separate gate. No secret values belong in probe argv. |
| `budget` | One fresh timezone-aware measurement≤300s old and≤60s in future; exact nonnegative byte/millicore numbers, positive host/root reserves, helper reserve≥128MiB, positive measured additional disk peak, swap floor, verified single-filesystem scope, measurement SHA and `max_incremental_usd=0`. Unknown or multi-filesystem accounting blocks this narrow renderer; review the actual filesystem-specific plan instead of claiming one filesystem. |
| `review` | Exact source configuration, target adaptation, image inventory, coverage manifest, independent oracle, owner-decision and retention-policy SHA values; `unsupported_source_features=[]`. Missing source settings, additional source services, aliases/ports/egress, tmpfs or other unrepresentable requirements must block this definition or have an explicit reviewed target adaptation. The tool does not verify those private artifacts or assertions. |

Read the reviewed binding only with its independently accepted byte hash and
write an unused output filename:

```bash
python -B scripts/server_rebuild_reference.py \
  --resolve-staging "$PRIVATE_BINDING" \
  --expected-resolution-sha256 "$REVIEWED_BINDING_SHA256" \
  --compose-out "$UNUSED_PRIVATE_COMPOSE"
```

Input must be a current-owner0600 regular single-link file, nonempty and≤512KiB.
The parent must already exist as owner0700. The tool opens every ancestor and
leaf through no-follow bound directory descriptors, trusts only current-owner
or namespace-root-owner nonwritable ancestors (literal root-owned sticky `/tmp`
is the exception), and checks their identities/modes before and after I/O.
Changed parent/file, duplicate JSON keys, NaN, bad hash or unsafe scope blocks.
Output uses exclusive create0600 and fsyncs file/directory; existing output is
never replaced. An I/O failure preserves any literal private partial output;
review it rather than retrying over it. Stdout exposes counts and hashes, not
paths/argv/env values.

Generated Compose fixes an internal network, no host ports/namespaces/devices,
no build/pull, cap-drop ALL, no-new-privileges, no implicit bind-directory creation,
no restart, no container logs and equal memory/swap limits. Target env files use
`format: raw`; the compiler does not open them. Included services share
`owner-approved-staging`; dependencies cannot become invalid because another
service's profile is inactive. The canonical service edges use
`depends_on.condition=service_healthy`, with DB also required by every DB-backed
service. Manual phase nodes never become fictional Compose services. Scope
filtering removes unaccepted services, so explicit selection or wildcard profiles
cannot start them from that rendered file. Profiles still grant no authority.
Auth/pooler startup writes remain declared. Retention requires exactly one
`--target staging` (or `--target=staging`),
the `PHASE9_STAGING_DB_DSN` key and a reviewed policy hash; production target and
`--i-understand-production` are rejected. Even accepted metadata grants no
deletion permission. Env values and actual command behavior remain unverified.
These deliberately isolated adaptations require review against captured source
behavior; no production networking/TLS/AI-provider parity is asserted.

A relevant offline syntax check uses an installed Compose2.30+ parser, explicit
empty env file, no interpolation and no env resolution. The test uses all
profiles **only to parse** the synthetic configuration. [`compose config`](https://docs.docker.com/reference/cli/docker/compose/config/)
and [`env_file`/profiles/resource fields](https://docs.docker.com/reference/compose-file/services/)
are the native definitions. Do not run config with actual secret resolution or
publish its expanded output. The parser test creates no container. The optional
2026-10-05 tests in that same retained module run serial cached-Ubuntu shell
fixtures for pooler command short-circuiting and healthy dependency ordering.
They do not start the ten services or run vendor migrations; see the
[startup command evidence](../../docs/rehearsal/compose-startup-repair-20261005/README.md)
and [health/bootstrap evidence](../../docs/rehearsal/compose-health-bootstrap-20261005/README.md).

## What is already derivable and what is not closed

The 2026-10-05 review found that the previous renderer rejected its own canonical
Supavisor `$(cat /etc/pooler/pooler.exs)` command and allowed declared DB RW mounts
to become RO. Both now fail or translate correctly at the existing boundary.
[Compose's literal-dollar rule](https://docs.docker.com/reference/compose-file/interpolation/)
supports the escaping; actual owned-container argv readback checks it.

| Concern | Automatically available from the current repository/environment | Minimum real-target fact or remaining implementation |
| --- | --- | --- |
| Compose/config | Ten service names, eight shared image inputs, pinned vendor bytes, required env-name inventories, known candidate commands and mounts; installed Compose parser and local cached image IDs/digests can be inspected without production access. | Actual deployed overrides, effective image entrypoint/argv and private env/config locators; no secret value is needed in public metadata. Observed tags do not prove currently running image IDs. |
| Health/dependencies | The compiler now derives bounded probe candidates and healthy service edges from the retained graph, preserving manual phase acceptance through target/reference-bound scopes. Actual shell fixtures prove delayed health waits and unhealthy/exited dependencies block downstream startup. | Selected-image probes and real application readiness still require readback. [Compose distinguishes running from healthy](https://docs.docker.com/compose/how-tos/startup-order/). A health result cannot accept a restore, migration or durable-worker phase. PostgREST14's [`--ready`](https://docs.postgrest.org/en/v14/references/cli.html#ready-flag) depends on the configured admin listener; a documented flag does not verify the deployed v14.12 image/settings. |
| Migrations | Supavisor's migrate→tenant eval→server argv, all86 migration paths/hashes, established-baseline requirement and retained013–086 engine are known. | Actual DB role/schema/extension/ledger state and exact version-compatible Auth/pooler migration results. Repo001–086 is not an empty-target bootstrap. A shell-fixture pass does not run Ecto/SQL or initialize tenants. |
| Volumes/backup | Declared PGDATA/custom/config/TLS/pooler mounts and the existing DB/globals/files coverage contract can be derived; the legacy backup remains one `postgres` export. | Actual extra mounts/attachments or their independently verified absence, every real database and consistent source oracle. Required RW syntax now blocks RO inputs, but ownership/content/size require target readback. |
| Rollback | Existing `production_deploy_gate.py` validates exact current/rollback sets and per-service references; a new synthetic ten-service test includes the three services sharing the Business image and rejects one missing pooler rollback binding. | The staging binding itself has one image set and no executable rollback transaction. Current plus verified rollback IDs, installed set and DB migration reversibility are target state; existing deploy/maintenance entries must consume a fresh gate. |

Do not request the full152-field inventory anew. Reuse these source facts and
local readbacks first. The server-only delta is the sanitized active override/
identity/custody map, real DB/ledger/coverage state, and fresh filesystem/load
measurements. Selecting an already-operated encrypted destination/decryption
custody remains a policy decision, not a field inferable from repository defaults.
Formal vendor image acquisition and builds from the existing CostFlow Dockerfiles
are environment work, not missing owner configuration. Those images are absent
from this local cache; this bounded check performs no pull or build and does not
qualify their current-version runtime compatibility.

The next source discovery needs only deltas against the four existing bundles:

| Existing bundle | Exact future owner-side readback | Why repository facts are insufficient |
| --- | --- | --- |
| `deployed_configuration` | Active Compose/override file identities; each container's actual image ID/RepoDigest/platform, effective entrypoint/argv, UID:GID, health command, environment **names** and private locators, nonsecret setting deltas, and current/rollback source provenance. | Tags and candidate commands cannot prove deployed overrides or cached-image contents. Verify probe binaries and result in each selected image; never emit expanded secret environment values. |
| `database_recovery` | Every actual DB name/owner; role attributes/membership, extensions and schema identities; session ID types; exact migration filename/SHA ledger; reviewed Auth/pooler metadata identities and independent recovery oracle. | The synthetic UUID baseline and 74-row013–086 ledger qualify the retained test path only. They are never copied into production or accepted as its baseline. No business rows/provider secrets are required for this metadata step. |
| `persistence_and_custody` | Effective mounts including image-declared volumes, target path ownership/filesystem/size and configuration/TLS hashes; attachments or verified absence; network/binding deltas and references to already-held secrets/keys. | Minimum repository mounts cannot prove hidden volumes, attachment coverage, private config or decryption custody. |
| `approved_target_and_policy` | Existing target identity, fresh load/free-space and measured stage peaks; accepted current/rollback identities; selected already-operated encrypted destination and retention/decryption responsibility; explicit retention approval only if that scope is needed. | Runtime admission and destination/custody decisions cannot be inferred from a stale host sample. No new key, grant, storage, host or paid resource is proposed. |

These future reads require the existing authorized administrator/DB channel.
The UID/GID998 host report tool and `cmd-im4yg8hw` report-only scope do not grant
Docker, DB, backup-file or production access. This preparation invokes neither
channel. Reuse [OWNER_RECOVERY_SETUP.md](OWNER_RECOVERY_SETUP.md) for the private
destination and execution decisions, rather than issuing another full inventory form.

## Minimum admission without added infrastructure

| Scope | Existing implementation / exact bounds | Remaining gate |
| --- | --- | --- |
| Accepted synthetic PG lane | Reuse run37146137477: one serial PG768MiB/1CPU/no swap/256PIDs, PGDATA256MiB+16MiB tmpfs, internal lifetime and controller-loss cleanup proved for the3,332-byte fixture. | No rerun; no production or ten-service inference. |
| Single-DB diagnostic | Evaluate one real same-host isolated restore first. Retained `phase9_local_dump_restore.py`:1CPU,512–1024MiB/no swap/256PIDs, PGDATA tmpfs128–512MiB and≤memory−256MiB, network none, no ports/pull/restart/logs, read-only root,≤300s intrinsic expiry and TERM/KILL5s. | Fresh≤5minute accepted file/image/wrapper identities, private read authority, decoded/restored size and runtime/load reserves. MemAvailable must cover container+helper+production reserve; each filesystem covers production reserve+additional stage peak. No15GiB deployment floor applies. |
| Bounded component diagnostic | Reuse that helper with the explicit [component plan](RECOVERY_COMPONENTS.md) and its own `costflow.same_host_components_budget.v1` budget; serial globals/DB/sequence/file restore in one disposable container. File tmpfs1–128MiB; PGDATA+file tmpfs+48MiB≤container RAM−256MiB. Source archives already resident remain in free-space accounting; new decode/stdin/output bytes are additional peak. | Plan SHA must match the exact accepted budget. Measured restored PGDATA peak must fit its tmpfs. Limits do not prove actual source fit; unsupported/oversize files or source features block before Docker. No services, keys or migrations are activated. |
| Ten-service target | Existing cloud CI with synthetic/sanitized data is the default full-stack rehearsal route. This private full-stack renderer describes a distinct isolated target; it does not impose that target rule on the same-host diagnostic. Sum concurrent CPU caps≤allocation and memory caps+host/helper reserves≤fresh MemAvailable; equal memory/swap caps disable swap. | Every full-stack size/cap remains unmeasured until evidence. No real production archive enters CI and no parallel ten-service stack is admitted on Lighthouse. Another existing target is a fallback after a measured scoped failure, not an assumed prerequisite. |
| Ten-service disk | Root free≥root reserve+measured **additional** peak, which must≥sum per-service writable peaks. Include staged archive/decode, PGDATA+WAL+index/temp growth, restored files/config, current+one verified rollback images and helper/verification output at each concurrent stage. Already resident bytes are in the free-space sample and not double-counted. | Verify actual Docker/data/mount filesystem identity. Use stage max only with proven exclusive scheduling; retained live artifacts still count at each stage. This renderer accepts only one accounted filesystem. Restore size cannot be inferred from compressed bytes. |
| Hosted CI | Reuse accepted native synthetic receipts; future ten-service synthetic/sanitized rehearsal may use existing CI with accepted zero-cost/time limits. | No CI activation/new run is performed here; production archives and credentials are excluded. |

The [disabled repaired components candidate](../../docs/rehearsal/components-sql-repair-20261004/README.md)
reuses that standard runner and formal image for three serial synthetic cases.
Its256MiB fixture tmpfs and the current512MiB diagnostic-route maximum are
test/implementation bounds, not a production data-size rule. Real production
budgets use fresh measured PGDATA/WAL/index/temp/files and stage growth;
review any required change within the existing helper before execution.

Startup scopes deliberately retain the complete ten-service metadata and
conservative aggregate budget validation before filtering emitted services.
They are phase controls, not a newly relaxed single-DB resource admission route;
use the retained diagnostic helper and its measured budget for that route.

The previous production sample (2026-10-03 05:38:28UTC) has MemAvailable
1,774,362,624bytes, root free13,866,549,248bytes and swap free204,800bytes.
It is stale and fails the15GiB deployment floor. It neither admits nor disproves
a separately budgeted same-host single-DB restore; obtain fresh measurements.
The retained example768MiB PG+128MiB helper+2GiB production reserve would need
3,087,007,744bytes, a1,312,645,120byte deficit; that reserve is illustrative,
not an accepted production value.

Before any future detached service starts, an authorized operator must establish
intrinsic deadlines, controller-loss stop/cleanup, exact identity readback and
runtime capacity monitoring for **all** processes. `restart:no`, stop grace,
profiles and `finally` do not supply that guarantee. Rendered configuration
does not execute recovery or migrations; only accepted phase hashes admit later
startup scopes. Reuse the
[owner setup sequence](OWNER_RECOVERY_SETUP.md), [bounded component mode](RECOVERY_COMPONENTS.md) and retained current
deploy/maintenance-rollback tools; do not run archived upstream bootstrap SQL
over restored data or replace the existing backup/restore framework.

The approved restore stage also needs a whole-stage deadline, bounded lifetimes
for every external restore/copy/decrypt child, target writer fencing, a failure
terminal and exact owned cleanup/readback. Future live inspect must account for
all effective mounts, including image-declared anonymous volumes. This compiler
does not inspect image `Config.Volumes`; omitted or unbudgeted implicit volumes
block execution even when JSON syntax/resource arithmetic passes.

The [2026-10-05 bounded projection fixture follow-up](../../docs/rehearsal/synthetic-projection-fixture-20261005/README.md)
closed the earlier empty-FLOW fixture prerequisite using retained initializer,
import, worker and provider paths, one cached ordinary PG15.8 and native
Python3.13.7. Four bootstrap and five import jobs succeeded; SQL/provider summary
matched50.00 and protected ledger/role/owner/ACL/RLS state did not drift. Positive
cleanup restored zero containers/volumes and the original five-image/network
inventory. This does not qualify the previous Business image, exact Supabase PG,
Admin, simultaneous ten-service Compose, production capacity or deploy/rollback.

The [later one-attempt official-PyPI Admin build](../../docs/rehearsal/admin-pypi-startup-20261005/README.md)
used clean dbc01f7 source, existing public CA/proxy, zero retries and bounded
resources. Base acquisition succeeded; pip failed with no candidates and no
recorded underlying response/cause. No Admin process/health qualification or
second request followed, and the exact six-cache-image/empty-runtime baseline
was restored. Do not interpret execution-tool permission as package-network
acceptance or equate this unknown failure with the earlier Tsinghua CONNECT403.

The [subsequent bounded Admin diagnosis and successful startup](../../docs/rehearsal/admin-pypi-diagnosis-20261005/README.md)
classified that official-source failure as Docker's inability to resolve the
existing proxy hostname (`EAI_AGAIN`), before CONNECT/TLS/HTTP. The same normally
resolved approved proxy endpoint was passed per build, with the same public CA,
official index and zero automatic retries. One corrected build and actual
isolated Admin health/auth-header/docs checks passed; exact cleanup restored the
six-image baseline. This adds the ninth canonical service process across serial
phases, not exact Supabase PG, simultaneous ten-service Compose, full auth/TLS,
production data/capacity or deploy/rollback qualification. No reference gate was
enabled, and original failed evidence is preserved.
