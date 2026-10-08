# Bounded recovery component preparation — offline evidence

2026-10-04, branch `prep/cloud-recovery-zero-spend-20261003`, preparation base
`744c7b5c506b6fd8dbba4b8553809364031aa3cf`. [validation.json](validation.json)
binds the exact helper, capture, coverage, resolver and canonical reference bytes
to this validation. Integration refs were not changed.

Using the preserved Python3.13.7 environment, the final focused lane passed
**474 tests, no failures/errors/skips**, with Ruff, eight-file compile and64 local
documentation link/anchor checks passing. The five pytest files were
`test_same_host_restore_diagnostic.py`, `test_phase9_local_dump_restore.py`,
`test_recovery_coverage.py`, `test_phase9_capture_business_restore_expected.py`
and `test_server_rebuild_reference.py`. The resolver tests parsed synthetic
Compose through the installed2.40.3 CLI; no container/daemon execution occurred.

The new path reuses the retained isolated same-host helper for reviewed globals,
serial mapped databases, fenced sequence replay and bounded private files.
Regression cases cover scope-specific budget/plan hashes, actual artifact bytes,
unsafe archives, mounted dump drift, database collisions, restoration/oracle
failures, late executor/sequence/oracle drift, exact final tree, unknown ownership,
cleanup failure/absence and interrupted-attempt component cleanup. Capture tests
cover snapshot import before queries, same-database epoch bindings, exporter
lifetime, short common-boundary and control-plane/file/sequence evidence, missing
or conflicting facts and declared duration/freshness limits. These tests use
synthetic fake-Docker/database adapters and do not execute pg_restore.

See the executable schema and order in
[RECOVERY_COMPONENTS.md](../../../deployment/server-reference/RECOVERY_COMPONENTS.md)
and the scope-specific minimum path in
[OWNER_RECOVERY_SETUP.md](../../../deployment/server-reference/OWNER_RECOVERY_SETUP.md).
One same-host single-DB restore can be considered with fresh measured limits;
15GiB is a deployment floor. Coordinated online capture replaces the default
long writer freeze where a common DB/global/file/sequence epoch can be established.
Ten-service startup remains a synthetic/sanitized existing-CI qualification lane.

No server, production data/credentials, container, grants, keys, storage,
deployment, migration, rollback, CI activation or paid resource was used. Real
component recovery, source size/custody and ten-service integration remain
unqualified. Native [run37146137477](../same-host-native-path-attempt-20261003/README.md)
and [fresh-cluster/TLS run37082582776](../../qualification/archive/2026-10-03-fresh-cluster-qualified/README.md)
were preserved without rerun and do not qualify this newly extended component
path. The saved `e7a82530` checkout remains unchanged and clean.

Ordinary JUnit/log/compile artifacts are private under
`/workspace/costflow-recovery-components-20261004` and expire seven days after
their validation timestamp. The sanitized hashes and conclusions above are the
durable evidence. Keep this task worktree until integration review; retire it
within24hours after merge/archive using a literal reviewed cleanup list.
