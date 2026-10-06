# Synthetic-only safe parent adapter — native CI disabled

This preparation addresses the exact `/opt` mode0777 rejection in
[run 37144438780](../same-host-native-diagnostic-attempt-20261003/README.md).
That immutable receipt already records real PostgreSQL 15.8 pg_dump and zstd
compression with exit0/empty stderr, source startup/37-row fixture checks and
exact-owned container absence. This repair does not rewrite or requalify those
observations. No new native Supabase run, full image pull or server call occurred.

The existing [synthetic harness](../../../tests/native_same_host_supabase_recovery.py)
uses one [test-only path adapter](../../../tests/synthetic_recovery_paths.py).
Before any image pull it opens every ancestor of the closed existing candidate
parents `/srv`, then `/var/lib`, with directory/no-follow descriptors. Every
ancestor must actually be root-owned, non-group/other-writable and on the same
device as `/`. A missing, linked, unsafe or different-filesystem candidate is
rejected; both rejected stops the run. No candidate's safety is assumed.

The adapter makes exactly one new random `costflow-ci-recovery-<32hex>` directory
under the selected parent, plus `state` and `daily`, all0700. It does not reuse
existing children, create parent directories, change `/opt` permissions, chmod
or chown an existing candidate, or retry creation. Held directory descriptors,
post-create child identities and full ancestor/device/inode/mode rechecks bind
only this run's root. Creation failures remove only identity-confirmed new empty
directories. Unbound or replaced directories are retained and reported through
bounded `root_created`, `children_created`, `cleanup` and `residue_possible`
facts; the receipt's VM-disposal flag includes such possible residue.

The adapter temporarily binds only `restore.DIAGNOSTIC_STATE` and
`daily.COMPONENTS` in the synthetic process, and sends the same observed binding
to the real controller child. The child reopens and verifies the full chain
before binding. No retained function, SQL, process result, source hash, image,
resource, owner, ACL, RLS, extension or restore assertion is replaced. Actual
`daily.diagnose`, retained `--same-host-decode`, `--same-host-diagnostic` and
`--same-host-cleanup` still execute. A `finally` restores production constants
and harness paths. Only the displayed daily directory is adapted; its status,
selection, hashes and failure predicates remain the real diagnostic's result.
If child attachment fails before the state path is safe, fixed stage/type/errno
facts use only the existing bounded private stdout. Parent collection accepts
only the closed binding-failure schema and fields; arbitrary stdout is excluded.

Production scripts are byte-for-byte unchanged from the approved source.
The production fixed `/opt/costflow/backups/daily` route, state directory, full
parent checks, command allowlist and saved TAT packets remain unchanged. This
adapter exists only under `tests/`; production commands expose no fixture path
parameter. Receipts record actual synthetic paths, production defaults and
`production_paths_qualified:false`. A synthetic success cannot accept production
paths, a production archive or the ten-container stack.

Private run files retain the existing ephemeral-VM disposal policy, and VM
teardown is not witnessed. Container cleanup remains the retained exact-owned
route. New fixtures are never placed in the shared production paths, and no
recursive file removal or Docker prune is added.

Focused verification is **443 passed, zero skipped**, with
[JUnit evidence](focused-tests.xml). Cases include unsafe ownership/mode,
symlinks, missing or different-filesystem parents, fallback selection, new unique
0700 directories, changed ancestors/devices/inodes, replacement at final binding,
child-record mismatch, exceptions restoring production defaults, root-stat/open
and child-stat residue, exact-empty creation cleanup, and stopping before image
pull when no safe parent exists. The adapter invokes real daily selection and
the retained bounded zstd decoder with matching source/decoded hashes and the
unchanged 16MiB/30s/2GiB-memory/4GiB-root budget. That local test explicitly models
root ownership/device facts because this executor is non-root; it does not claim
native root or PostgreSQL qualification.

Separately, the [native root path proof](native-root-path-proof.json) used only
the existing cached small Ubuntu image, Python3.10.12, UID0, no network, no extra
capabilities, 128MiB/no swap, 0.5CPU and64 PIDs. Read-only exact helper/adapter
copies were mounted; only the fixture container's own root filesystem was
writable. Actual stat selected safe root-owned0755 `/srv` on the root device;
new0700 fixture paths, real retained daily selection/hash, a clean child opening
the same chain, permission-change rejection and exact literal proof-file/empty
directory cleanup passed. The exact proof container was absent afterward. This
cached image has no zstd: no native decoder or PostgreSQL result is claimed by
that proof. No dependencies or images were installed.

Requested directed read-only review found and corrected two issues: final child
binding now compares each newly created inode, and partial creation reports
possible residue. The final review has no material source blockers; execution
results and source hashes are bound in [qualification.json](qualification.json).

The [workflow](../../../.github/workflows/same-host-recovery-synthetic.yml)
remains `false &&` with blank source/tree. The proposed creation-only, attempt1
ref is `cloud/same-host-recovery-path-qualify-20261003`. All original limits remain:
standard Ubuntu24.04/25min, 1080s work plus120s cleanup, one649MiB fixed image pull
with240s deadline, initial10GiB/4GiB and runtime4GiB/2GiB, 4GiB growth bound,
serial single PG768MiB/no swap/1CPU/256PIDs/256MiB PGDATA, network none, no ports,
read-only PG root, 8MiB dump/16MiB decoded, 24KiB diagnostics within64KiB receipt,
one-day artifact. Existing reviewed $0/Stop allowance is not refreshed here.

Parent approval of the exact frozen source is still needed for one future native
run. Native target restore, source oracle preservation, controller-loss expiry
and cleanup, production backup and deployment/rollback remain unqualified.
Ordinary output expires2026-10-10; worktrees retire within24hours after archive
or merge. The saved e7a82530 candidate and Python3.13.7 remain intact.
