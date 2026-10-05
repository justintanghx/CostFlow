# Compose startup boundary repaired and locally exercised

2026-10-05. Ordinary preparation branch `prep/cloud-compose-startup-20261005`,
base `0bb8e50cf56fbae27d1b76d8dd289e560af80893`. Two existing renderer errors
were reproduced and repaired without a second Compose or migration framework.

| Reproduced defect | Existing behavior | Repair |
| --- | --- | --- |
| Canonical Supavisor migrate→eval→server command contains `$(cat /etc/pooler/pooler.exs)`. | Rejected as `resolution_argv` before Compose could be generated. | Hash effective container argv unchanged, then double every dollar only at Compose emission. Container substitution survives; caller-environment interpolation is prevented. |
| PGDATA declares RW access. | A target binding could silently make it RO and still pass. | Enforce both declared RO and RW access; template now derives both flags. Read-only PGDATA fails `resolution_mount_access`. PostgreSQL custom RW mount uses the same guard. |

The canonical runtime/vendor/migration files remain byte-identical.
[baseline-rejections.json](baseline-rejections.json) binds the actual old/new
observations. No production database or server was used.

## Actual local checks

The final relevant run passed **137 tests**, zero failures/errors/skips, in
**5.650seconds**:110 existing-renderer/Compose contracts and27 retained deploy-gate
contracts. It includes a new ten-service current/rollback mapping check:
eight images per generation, the three Business services sharing one identity,
and rejection when the Supavisor rollback reference is missing.

Docker28.4.0 and Compose2.40.3 are installed; daemon endpoint is the local
`unix:///var/run/docker.sock`. The existing compiler CLI emitted all ten services
from the retained synthetic binding. Native `compose config` passed both with
env resolution disabled and with ten explicit private synthetic env files.
Eight commands were derived from canonical repository candidates; Auth and
retention retain visibly synthetic stubs. Only env-file locators were adapted
for the resolving parse; all values were `synthetic-unused`, and no service was
started by these checks. [config-observations.json](config-observations.json)
records counts, mount access, exact private output hashes and scope.

Three serial native Compose runs translated only the pooler service into an
already-cached public Ubuntu shell fixture. No registry pull, image build,
network, host bind, named volume or formal-service process was used.
[native-shell.jsonl](native-shell.jsonl) preserves actual owned-container IDs,
effective command equality, output and exact filtered absence readback:

| Synthetic stage outcome | Actual exit | Actual stdout |
| --- | ---: | --- |
| migrate0, eval0 | 0 | MIGRATE → EVAL with exact fixture-file content/target env → SERVER |
| migrate7 | 7 | MIGRATE only |
| migrate0, eval9 | 9 | MIGRATE → EVAL; no SERVER |

Each fixture used64MiB RAM/equal swap cap,0.25CPU,32PIDs, read-only root,
cap-dropALL/no-new-privileges, two1MiB tmpfs mounts, no network and a20second
in-container timeout. Image ID/digest, CPU/PIDs/tmpfs/security bounds were read
back from the actual container. Cleanup removed only the accepted exact owned ID
and required a successful exact-name filtered list returning empty; transport
failure cannot be reported as absence.

The first native attempt exited126 because the fixture executable tmpfs lacked
`exec`: three failures and one unit pass. All three initial names were later
confirmed absent by successful filtered readback. The fixture mount was corrected;
three native cases then passed. Independent review subsequently tightened cleanup
and resource readback, and the final137-test run includes those corrections.
Original failure and intermediate evidence remain private and separately hashed;
they were not rewritten as final acceptance.

Reuse the existing test module from an authorized Linux checkout. Select an
**already-cached** immutable public shell image; the test refuses to pull it.
Use an unused private output/root and precreate the JSONL as0600:

```bash
PYTHONDONTWRITEBYTECODE=1 \
COSTFLOW_TEST_COMPOSE_IMAGE="$EXISTING_CACHED_UBUNTU_DIGEST" \
COSTFLOW_TEST_COMPOSE_EVIDENCE="$PRIVATE_0600_JSONL" \
python -B -m pytest -q tests/test_server_rebuild_reference.py \
  tests/test_production_deploy_gate.py \
  --basetemp="$UNUSED_PRIVATE_TEST_ROOT" --junitxml="$UNUSED_PRIVATE_JUNIT"
```

Require `test ! -e "$UNUSED_PRIVATE_TEST_ROOT"` before pytest: its basetemp may
otherwise delete prior evidence. This is a local reusable test, with no new CI.
Full product/Qt and accepted native recovery GHA were not repeated. Ruff, compile,
Git whitespace and changed-document links were checked; independent review binds
the final sources and evidence in [validation.json](validation.json).

## Closure and remaining work

The [updated operating definition](../../../deployment/server-reference/STAGING_RESOLUTION.md#what-is-already-derivable-and-what-is-not-closed)
separates automatically available configuration from real-target facts.
Service names/shared-image topology, eight candidate commands, env-name
inventories, mount contracts, health candidates, phase graph and86 migration
hashes are already available in Git. Cached image identities, Docker/Compose
versions and local resource facts are directly inspectable without the owner.

The generated Compose has **no healthchecks, depends_on or rollback image set**.
Profiles and recorded phases do not enforce healthy startup or migration
completion. Neither the shell fixture nor parsing ran actual GoTrue/Supavisor,
SQL/Ecto migrations, DB restore, tenant creation, PGDATA/custom bind-volume access, complete
backup, application processes or rollback. Their implementation/runtime closure
remains unfinished; owner data alone does not complete it.
Formal image acquisition/build and version-compatible bootstrap are reusable
environment work, not a request for all152 owner fields.

Only the sanitized active override/image/custody delta, actual DB/extension/
ledger/coverage state, current verified rollback identities and fresh real-host
resource measurements require the server. Existing encrypted destination and
decryption custody selection remains an owner policy decision.
No production access/mutation, permissions/grants, real keys, CI run or new paid
resource occurred. Preparation remains inert and unmerged. Private fixture/config/
JUnit output expires after seven days; exact paths and hashes are in validation,
and deletion still needs a separate literal reviewed list.
