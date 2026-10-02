# Private PostgreSQL 15.8 source qualification

This preparation adds a stdlib-only, private-prefix official PostgreSQL source
provisioner and an **inactive** one-job Linux reconstruction workflow. It does
not change auth, Windows, integration branches, production, or account settings.
The prepared Python 3.13.7 checkout remains separate. The one authorized clean
Linux source reconstruction passed in run 37047075696 on implementation
`0b2f1de6520535a0178df559c0f889a55c26757b`. Its exact sanitized receipt and
run/artifact identity are preserved in the
[dated qualification archive](../qualification/archive/2026-10-02-private-postgres-source/README.md).
Later API preparation is not retrospectively qualified by that historical run.

## Source and acquisition boundary

The only acquisition URL is the official release distribution:

- `https://ftp.postgresql.org/pub/source/v15.8/postgresql-15.8.tar.bz2`
- SHA-256 `4403515f9a69eeb3efebc98f30b8c696122bfdf895e92b3b23f5b8e769edcb6a`
- [Official checksum](https://ftp.postgresql.org/pub/source/v15.8/postgresql-15.8.tar.bz2.sha256)
- Official Git tag metadata: `REL_15_8`, commit
  `3cc5e51ab4507b33acc82684b7d79ac43b8a6b5d` in
  [postgres/postgres](https://github.com/postgres/postgres/tree/REL_15_8).

The release package's digest is the build identity. The tag commit is supporting
metadata, not a claim that release-generated files equal a Git export. Archive
members are validated before extraction, redirects refused, and size/time
bounded. Release timestamps are preserved because generated parser files must
not become older than their inputs.

The current local environment denied the official FTP checksum route with
`URLError <urlopen error Tunnel connection failed: 403 Forbidden>`. That route
was stopped before downloading source; it has not been retried. The successful job
used an independent standard GitHub-hosted runner's ordinary access to this
same official URL. There is no alternate host, proxy adjustment, account change,
registry change, DockerHub request, or arbitrary third-party source fallback.

## One job's scope

`scripts/private_postgres_source.py` requires an unprivileged, single-threaded
Linux process with the stdlib kernel pidfd APIs and
checks GCC, Make, Perl, pkg-config, OpenSSL/zlib versions, headers, linker
libraries, and a small compiled executable before downloading. Missing
prerequisites fail the job; no apt, sudo, system installation, Go toolchain, or
Docker runtime is used. The release distribution supplies pregenerated parsers;
Flex/Bison are not required. See the official
[build requirements](https://www.postgresql.org/docs/15/install-requirements.html)
and [pgcrypto OpenSSL requirement](https://www.postgresql.org/docs/15/pgcrypto.html).

Configure uses `--without-readline --with-openssl` and a fresh task-owned private
prefix. The source build uses at most two Make workers, a 20-minute main-build
limit, and a 24-minute overall execution deadline including cleanup; the workflow allows 30 minutes
including checkout and evidence. Ordinary build output and all binaries are
deleted with a frozen literal deletion manifest after proven shutdown. No cache
or binary artifact is published. Inherited soft limits cap each process at
2 GiB address space and 20 minutes of CPU, disable core dumps, and restrict
execution affinity to at most two CPUs. These are per-process limits, not an
aggregate memory cgroup; the bounds are recorded and the parent's limits restored.
The work alarm/deadlines reserve the final 30 seconds for cleanup. Shutdown waits,
process scans, and file-deletion steps are clamped to the overall deadline; an
exhausted cleanup budget fails closed and keeps any still-owned resources/files.

One activated job contains the whole PostgreSQL reconstruction and these actual
checks: exact 15.8 executable, synthetic initdb, executable/data/PID-start binding,
sole owned IPv4 loopback listener, server version `150008`, synthetic database
identity, pgcrypto's known SHA-256 digest, builtin UUID, SQL persistence under an
`auth` schema, and a synthetic `supabase_auth_admin` role without elevated flags.
PostgreSQL runs in the foreground, with its Popen handle and private session
registered while cancellation is blocked. The exec wrapper restores the child's
original signal mask; no `preexec_fn` is used. Readiness requires a complete
pidfile with `ready` status plus the exact owned listener, not just an open port.

PostgreSQL workers create separate sessions. Cleanup therefore also inventories
same-user processes born during this task whose executable or cwd is inside its
unique private root. It records their start identities before stopping the
postmaster, uses pidfd handles with post-open identity checks to signal observed
workers, and requires their process paths to disappear. Cancellation remains
blocked through shutdown, absence proof, literal deletion, and receipt writing.
Every command, including successful commands, receives process-group cleanup.

A missing pidfile or closed port cannot authorize deletion. An ambiguous spawn,
registration failure, inaccessible candidate process, surviving recorded zombie,
abnormal foreground postmaster exit (including forced SIGKILL), or failed absence
proof preserves all owned files and reports `cleanup_incomplete`. Normal status-0
postmaster exit is also required, because PostgreSQL's graceful shutdown reaps its
separate-session workers; unknown orphan zombies after abnormal shutdown cannot
be reliably attributed by executable/cwd. File-unlink failures separately report
possible partial deletion, rather than claiming every file was preserved.

It stops only owned processes, proves its loopback listener is absent, and removes
only its task directory after those checks. TCP auth rejects all hosts; SQL uses
a private Unix socket. No password, production input, or real key is needed.

The historical job completed all those PostgreSQL checks against one frozen
source in one clean runner within the bounds. For future coordinated work,
missing libraries, blocked official access, compiler failure, or time exhaustion
produce failure rather than a fallback. It does **not** run the native GoTrue /
PostgREST / shipping-backend harness, the product's complete gate, Supabase image
parity, Kong/full-stack parity, or production parity. A PostgreSQL pass alone
does not qualify those layers.

## Historical activation — do not repeat

The original inactive preparation workflow is restricted to a newly created
`cloud/private-postgres-qualify-20261002` branch and a change to its own YAML.
Its job additionally requires the repository identity, a push creation event,
an all-zero prior SHA, and run attempt 1. Its literal `false &&` gate and empty
source/budget values keep it inactive. Preparation or integration pushes do not
match; there is no PR, schedule, dispatch, matrix, or second job. A rerun fails
the attempt guard. Do not create/delete/recreate an activation branch to retry.

Before activation, the parent reviews the frozen preparation commit/tree and
the diff, then freshly reads existing GitHub Free account controls and allowance.
Record the UTC observation within one hour of startup, `$0` Actions Stop usage,
at least 60 free minutes (30 worst-case plus 30 reserve), and at least 2 MiB of
free artifact storage. Historical 14:53 billing evidence is not an activation
attestation. Guards validate the parent's snapshot; the job does not query live
billing or change account settings. A remaining allowance or account-control
uncertainty blocks activation without purchasing anything.

The following is the historical activation procedure; its branch already exists
and its sole attempt succeeded. Do not execute it again. A future source-PG plus
native-auth milestone requires a separately reviewed coordinated workflow and
fresh source/budget pins. The historical procedure substituted reviewed published
commit `P`, tree `T`, and fresh budget observations:

```bash
git fetch origin cloud/private-postgres-source-20261002
git ls-remote --heads origin refs/heads/cloud/private-postgres-qualify-20261002
# Required: no existing activation branch; also inspect that no prior run exists.
git switch -c cloud/private-postgres-qualify-20261002 P
# Edit ONLY .github/workflows/private-postgres-source.yml:
# replace leading `false &&` with `true &&`;
# FROZEN_SOURCE_SHA=P, FROZEN_SOURCE_TREE=T;
# REVIEWED_PLAN=GitHubFree, REVIEWED_ZERO_USD_STOP_USAGE='true';
# BUDGET_REVIEW_UTC=fresh ISO UTC, FREE_MINUTES_REMAINING=observed integer,
# FREE_STORAGE_MIB_REMAINING=observed integer. MAX_INCREMENTAL_USD stays '0'.
git diff --check
git diff -- .github/workflows/private-postgres-source.yml
git add .github/workflows/private-postgres-source.yml
git commit -m "Activate one reviewed private PostgreSQL source qualification"
git push origin HEAD:refs/heads/cloud/private-postgres-qualify-20261002
```

The activation YAML is a separate commit. Checkout explicitly uses `P`; the
provisioner verifies clean HEAD and tree `P/T`. Thus review-source identity and
activation identity remain inspectable. Parent review and the single activation
occurred on 2026-10-02; the dated archive records both original identities.

Only the explicit JSON text receipt (maximum 2 MiB, retention one day) is
uploaded. It records source/archive/binary hashes, compiler/library inventory,
literal command argv and bounded log tails, checks, status, and cleanup evidence.
Full build logs, database/source trees, and binaries are not uploaded. A missing
receipt cannot turn a failed job into a pass. All parity flags remain false.

## Offline preparation checks

Run with the prepared Python 3.13.7 environment, from this task checkout:

```bash
/workspace/CostFlow-Recovery-venv/bin/python -m pytest -q tests/test_private_postgres_source.py
/workspace/CostFlow-Recovery-venv/bin/python -m ruff check scripts/private_postgres_source.py tests/test_private_postgres_source.py
git diff --check
```

Contracts cover pinned identity/dirty-check rejection, stale/insufficient budget,
archive traversal/link/duplicate rejection before writes, digest and timestamp
preservation, fresh/symlink path guards, literal subprocess arguments and clean
child environments, actual owned-process timeout termination, real cancellation
between Popen and registry insertion, registration failure, startup cancellation
before pidfile creation and with a delayed listener, LISTEN-before-ready handling,
separate-session synthetic worker termination, pidfd identity/capability rejection,
cleanup-denial retention without a pidfile, bounded resource limits, and owned cleanup
without following external symlinks, and the inactive bounded workflow topology.
They do not synthesize a successful PostgreSQL runtime receipt. Signal-boundary
contracts run in fresh stdlib-only child processes, avoiding pytest's Qt/BLAS
threads. The prepared app Python 3.13.7 lacks its optional pidfd bindings; actual
kernel-handle contracts therefore use the already installed `/usr/bin/python3`
3.12 runtime, which exposes both APIs, matching the workflow's Ubuntu system
Python route. The provisioner refuses missing APIs rather than downgrading its
safety checks. The application venv and locks are unchanged.

## Reusable empty-database lifetime (preparation only)

The new `owned_source_postgres(args, host_auth="loopback-scram")` context in
`scripts/private_postgres_source.py` builds the same pinned official PG15.8 and
pgcrypto into a fresh private prefix. It initializes an empty `costflow_shadow`
database, keeps the registered foreground postmaster alive, and yields a
`PostgresEndpoint`. It does not call the standalone qualification fixture.
No auth schema, auth role, auth table or pgcrypto SQL extension exists at yield;
the installed pgcrypto extension files are available for the caller's fixture.

Required `argparse.Namespace` inputs are `source_commit`, `source_tree`, absolute
fresh `task_root` and `receipt`, `download_official=True`, and
`ci_budget_check`. Optional `ci_budget_ref` must be an explicitly reviewed literal
`refs/heads/cloud/...` matching `GITHUB_REF` when CI checks are enabled; its default
is the historical PG-only activation ref. Supplying a future ref does not activate
CI or replace fresh parent-reviewed billing evidence. Use a clean checkout at the
published implementation commit/tree, and run from that checkout. All original
archive, prerequisite, ownership and literal-cleanup boundaries remain required.

A lease defaults to a 120-second cleanup reserve, accepts
`cleanup_reserve_seconds` from 120 through 300, and accepts `absolute_deadline` as a
shared `time.monotonic()` value. That deadline may only shorten the 24-minute
provisioner ceiling. Endpoint `work_deadline` is the shared total deadline less
this reserve; `cleanup_deadline` is the shared total deadline. Build, initialization,
caller work, PG cleanup and receipt creation share that clock. A caller must stop
its providers before leaving the lease and within its allocated cleanup reserve.
Do not nest a timer that restores an elapsed outer deadline as a fresh interval.
The provisioner now subtracts elapsed time when restoring a pre-existing timer.
CPU affinity remains at most 2, build jobs 2, address space at most 2GiB per process,
CPU 1200 seconds per process and core dumps disabled; there is no aggregate cgroup
memory claim. The lease uses max_connections=16, shared_buffers=16MB and work_mem=1MB.

Endpoint fields are `host="127.0.0.1"`, allocated `port`, `database`, `admin_user`,
`socket_dir`, `prefix`, `postgres_pid`, `source`, `work_deadline`,
`cleanup_deadline`, and `proc_start_ticks`. The local `admin_dsn` property is a
password-free, URL-encoded private-socket bootstrap connection; do not journal
full DSNs. `verify_live()` fails unless the registered foreground process is
alive within the work deadline and its start ticks, executable, data directory
and sole loopback listener still match. It returns a sanitized ownership snapshot.
`as_dict()` includes that snapshot and numeric deadlines, and omits DSNs and
credentials. Initial SQL verifies server_version_num=150008, database/admin identity
and zero public/auth tables and zero pgcrypto extension instances. The endpoint
verification relies on that readback plus unchanged process identity; it does
not independently rerun SQL or perform password authentication.

The only permitted TCP HBA rule is SCRAM for `costflow_shadow` at 127.0.0.1/32,
followed by initdb's host rejects. Private socket bootstrap trust is restricted
by the 0700 task/socket directories; no global trust is installed. The auth adapter
owns caller-generated synthetic passwords, setting them through private SQL stdin
and proving valid-password success and wrong-password rejection before publishing
its readiness snapshot. Passwords must stay out of argv, environment inheritance,
receipt tails and journaled DSNs. Provider artifacts, working directories and
process registries belong in a separate sibling root outside the PG task root.
The PG registry deliberately identifies owned descendants by private executable
or cwd, including PG workers in separate sessions.

The direct context requires an unprivileged Linux interpreter with pidfd APIs and
one thread for its entire lifetime. Do not introduce worker threads or thread-pool
async work inside that interpreter. The prepared app Python 3.13.7 lacks those
pidfd bindings, while `/usr/bin/python3` supplies them. For the app/native adapter,
use a separate stdlib-only supervisor with caller-owned pipes:

```text
/usr/bin/python3 -I -B scripts/private_postgres_source.py \
  --serve --source-commit <exact-commit> --source-tree <exact-tree> \
  --task-root <fresh-absolute-PG-root> --receipt <fresh-external-json> \
  --download-official --host-auth loopback-scram \
  --absolute-deadline <shared-monotonic-deadline> --cleanup-reserve-seconds 120
```

On readiness it writes one newline JSON object with schema
`costflow.private_postgres_control.v1`, status `ready`, and endpoint metadata;
each encoded reply is bounded to 4096 bytes. Send `{"command":"verify"}` plus newline
before sensitive assertions to receive status `verified` and fresh ownership
proof. After provider/API shutdown send `{"command":"stop"}` plus newline. A
`stopped` response with `cleanup_complete=true` occurs only after successful PG
process/listener and literal-file cleanup plus external receipt creation. Control
lines are bounded to 256 bytes, at most 128 commands, and accept only those exact
objects; EOF, invalid input and the absolute deadline fail and exit through owned
cleanup. Register and reap the supervisor in the caller's registry. On caller
failure, stop its providers before requesting PG stop; keep the pipe open until
that ordering is complete. EOF alone cannot prove caller-owned providers stopped.

The source-PG receipt remains a component receipt: its
`auth_integration_qualified`, `supabase_image_parity` and `production_parity` flags
stay false. Offline lifecycle tests and code review qualify this API's contract;
the earlier PG-only success validates the frozen 0b2f1de implementation, not a
combined auth run or this refactor. The auth owner will integrate its published
[contract](https://github.com/justintanghx/CostFlow/blob/8d7645696e9e9d51f6d07f4bcb5d2307afb312df/docs/rehearsal/native-source-postgres-contract.md) and prepare one later coordinated
milestone. No additional workflow or provider run is activated by this branch.
