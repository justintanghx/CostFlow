# Disabled native components qualification candidate

Prepared 2026-10-04. **Offline checks only; no native run is accepted yet.**
The [single-job workflow](../../../.github/workflows/same-host-components-synthetic.yml)
is hard-disabled and all source/review/quota fields are blank. The
[candidate](../../../tests/native_same_host_components_recovery.py) reuses the
accepted native I/O, private-path and receipt adapters and the retained
[component restore helper](../../../deployment/server-reference/RECOVERY_COMPONENTS.md).
It does not invoke the earlier single-DB/decode/SIGKILL lane or replace that
lane's accepted evidence. Production data and credentials have no input route.

Offline evidence:216 focused candidate/retained-adapter/helper tests passed
with no failures or skips; Ruff, two-file compile and27 local links/anchors
passed. The retained helper, native adapter and runtime reference bytes are
unchanged. [validation.json](validation.json) binds source and JUnit hashes;
ordinary private test output expires2026-10-11. No production/native claim is
derived from these offline tests.
Retained synthetic-only JUnit/Ruff/static evidence is under
`/workspace/costflow-components-native-proposal-20261004` (directory0700,
files0600); the exact expiry and receipt hashes are recorded in validation.

## One later parent approval

Review [plan.json](plan.json), [approval.template.json](approval.template.json),
the exact published preparation commit/tree and source hashes in
[validation.json](validation.json). The template is inert and unsigned; the
parent must fill the frozen source commit/tree, exact review identity and fresh
quota evidence under its existing authority. This package grants no execution.

The parent can later approve **one** activation-branch creation at
`cloud/same-host-components-qualify-20261004`, using the frozen preparation
source, the reviewed workflow activation delta and the three cases below.
Only that later activation may remove the literal `false &&` and populate
the blank fields. No activation branch, dispatch, rerun or CI configuration
change is performed by this preparation. Creation-only push, repository/ref,
attempt1 and shared native-recovery concurrency gates prevent a second lane
from being casually scheduled. A failed or uncertain run needs a new review;
it cannot use attempt2 or replay the same creation event.

For a private repository, standard Linux runner minutes consume the owner's
existing included allowance; artifact storage shares the owner's storage pool.
The parent must review the **actual** existing GitHub Free allowance, concurrent
usage, pooled/accrued storage and applicable existing $0 Stop usage controls
before activation. Require at least15 free minutes and128KiB available storage,
with timezone-aware review no more than6hours old. Blank, stale, future, unknown
or nonfinite values fail before fixture or Docker work. No billing API is called
and no currently available quota is asserted here. Standard runner charging and
storage accounting are described in [GitHub's Actions billing documentation](https://docs.github.com/en/billing/concepts/product-billing/github-actions);
existing stopping controls are described in [budget settings](https://docs.github.com/en/billing/how-tos/set-up-budgets).
Do not change billing settings, buy minutes/storage or use a larger runner.

## Exact bounded native scope

One existing standard `ubuntu-24.04` x64 job, at most15minutes. The run step
has13minutes:660seconds work plus a separate90second owned-cleanup reserve.
Receipt validation has1minute. Source preparation and all three cases are
serial; at most one PG container is active, with1CPU,768MiB RAM/no swap,
256PIDs, read-only root, no network/ports/logs and intrinsic180second lifetime.
PGDATA tmpfs is256MiB and the components file tmpfs is8MiB. Initial runner
MemAvailable must be at least4GiB and root free10GiB; runtime reserves are2GiB
memory and4GiB root, with root growth at most4GiB. VFS backing is rejected.

Reuse the existing formal `linux/amd64` image:

```text
supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b
image ID sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d
```

Verify cached digest/image ID and existing pinned startup defaults. If absent,
allow at most one public image pull, bounded to240seconds; no retry, alternate
image, dependency installation, private registry login or production build.
Source and restored PGDATA sizes are observed with native `du`; fixture fit,
SQL/image compatibility and overall duration remain pending the accepted run.

| Case | Native evidence required |
| --- | --- |
| `components_positive` | A fresh source seeds `postgres` and `_supabase`,37 rows each, then captures real custom dumps, raw globals and independent source oracles. Reconcile two NOLOGIN roles, membership and role settings; preserve table/sequence owners, explicit ACL, RLS/policy, extension, DB owner/settings/role-in-DB setting. After each real pg_restore, inject sequence93/called; the helper must replay41/not-called and read back both DBs. Restore six exact tar members across files/configuration/attachments, verify mode/UID/GID/content/tree, then repeat all final oracles and owned cleanup. |
| `corrupt_secondary_dump` | Preserve primary-first ordering. The primary must actually restore before a coverage-bound secondary PGDMP fixture fails native pg_restore. Require the specific failure, fail-stop and identity-verified cleanup/absence. |
| `late_primary_oracle_drift` | After real file-tree readback, mutate the owned synthetic primary fixture through native psql. The final independent DB oracle must detect drift and require fail-stop plus identity-verified cleanup/absence. |

The source has no application, external writer or public route; both DBs are
seeded before the bounded synthetic maintenance capture. This candidate does
not qualify the coordinated online capture protocol, full ten-service startup,
Auth/Supavisor migrations, secret usability or real production recovery.
Coverage service, transfer and custody bindings are explicitly **synthetic**;
no offhost transfer or destination selection occurs. Unknown container identity
blocks removal. Only the four literal expected names can enter final cleanup;
there is no label-wide delete, image prune or archive cleanup.

Only `receipt.json` is uploaded:64KiB maximum public structured text, within
the128KiB total result ceiling, retention1day. No dump, raw SQL, file archive,
config, credential, diagnostics directory or private synthetic fixture is an
artifact. Private files/images are left to ephemeral runner teardown, whose
completion is not claimed by the receipt.

## Production budget remains a separate measured decision

The256MiB native fixture and current128–512MiB diagnostic tmpfs range are
**test/route bounds, not a production PGDATA policy**. A production candidate
must derive actual PGDATA/WAL/index/temp, files, staged artifacts/image growth
and production reserves from fresh measurements and a scope-specific budget.
If those exceed this diagnostic route, stop that route and prepare a reviewed
capacity/path adjustment through the existing helper; do not invent a512MiB
production maximum or conclude a second host is mandatory from the test cap.
No limit is widened before those measurements and review.

The next server read-only sample remains deferred to the owner's signed
authorization window. Its [short operation pointer](../../../deployment/server-reference/NEXT_READONLY_SAMPLE.md)
reuses the already prepared Content-only update and existing caller. It creates
no command, broker, grant, key, storage or cloud resource.
