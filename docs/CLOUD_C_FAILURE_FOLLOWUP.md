# Complete C failure follow-up — 2026-10-01

Run [36829048418](https://github.com/justintanghx/CostFlow/actions/runs/36829048418)
executed all 734 retained C nodes at `ed1f2c3c5195e054f063146082daeec83758964e`:
Windows 716 passed/4 failed; Linux recovery 14 passed. No errors/skips/duplicates.
Aggregate correctly rejected Windows exit 1. This is not a C pass or release approval.
The workflow commit is `a29007206167376c4892fda2be3e801ce8b6a1d6`.

## Four failures and minimal repairs

1. `tests/test_project_financial_seal_migration_postgres.py::test_candidate_059_requires_actual_baseline_ledger_before_any_schema_change[058]`
2. `tests/test_project_financial_seal_migration_postgres.py::test_candidate_059_readback_rejects_constraint_acl_and_index_drift[058]`

Both passed historical release `2.4.0` to a guard bound to the current signed
release (`2.4.6`). Commit `2ba4febe` originally introduced that dynamic binding
when current release was 2.3.2; `_candidate_059_migration_sql` independently uses
the same current-release binding. The fixed legacy contract is migration 059's
catalog/hash, not permission to use an obsolete release identity. Tests now use
the current helper identity and explicitly assert 059-only/exact hash. The 058
database, missing-ledger refusal, atomicity and all ACL/constraint/index drift
assertions remain. Current shipping still requires 045–086 and rejects the
059-only helper. The guard's behavior is unchanged; its stale error text now
names the actual required version. Wrong profiles and old releases remain denied.

3. `tests/test_publication_flow_identity_postgres.py::test_complete_flow_bundle_without_project_financial_publication[profiles-small]`

The shipped runtime creates lazy async snapshot clients; the fixture replaced
only the synchronous client during construction. The async manifest request
therefore attempted DNS for `testserver`. The fixture now bridges both socket
transports to its real TestClient/API/PostgreSQL, keeping the original factory,
raw encoding headers/bytes, validation and cache assertions. Patches remain
active through reads/shutdown. New assertions require manifest and bundle reads
through that transport and closure of all async clients. No SQL/API response is
fabricated and no production transport implementation changes.

4. `tests/test_project_profile_edit_navigation_postgres.py::test_profile_grid_edits_survive_navigation[navigate-project_info-086_production_occ]`

A deterministic product race was reproduced: a snapshot worker has finished,
but its queued failure has not reached the GUI. A same-scope refresh reused that
finished worker's generation; the late failure then stranded the requested view.
The fix coalesces only **running** workers. A successor receives a new generation,
so the retired callback cannot invalidate it. No retry, sleep increase, exception
suppression or weakened snapshot validation was added. Two real-QThread tests
cover publication-pending and authority-invalidated failures; both fail before
the fix and pass after it. Existing live-worker coalescence and genuine current
failure checks still pass.

The original Windows artifact contains only a sanitized diagnostic ID, not the
underlying navigation exception. The reproduced race causes the same failed
assertion/UI state; exact Windows exception attribution remains unproved until
native follow-up. This is not a claim that every possible publication race is fixed.

## Local evidence and limits

Evidence: `/workspace/costflow-c-fixes-20261001`. Original failed-run artifacts
remain under `/workspace/costflow-c-ci-20261001`. A workspace-only PostgreSQL
17.11 instance uses an isolated loopback port and disposable synthetic database;
no system package installation or production connection.

- Migration module: before 2 passed/2 failed; after all 4 plus shipping guard pass.
- New navigation regressions: before 2 failed; after 2 plus 6 adjacent UI tests pass.
- Forced real SQL/API navigation: fails before, passes after the narrow fix.
- All 10 navigation parameters plus 6 factory cases pass in Linux diagnostics.
- Fixed profiles-small real API/SQL diagnostic passes; cancellation/network 14 pass.
- Deployment module comparison: baseline 62 failed/162 passed; changed 60 failed/
  164 passed. All 60 remaining failures have identical node identities; no new
  failures. They are retained in the evidence ledger, not silently resolved.
- Exact C inventory remains unchanged: 720 Windows + 14 Linux. Two additional
  regression nodes extend retained coverage; no old node is removed or filtered.

Linux diagnostic runs explicitly substitute test protectors using an external
plugin. That plugin is not committed or proposed for Windows CI. Those runs prove
SQL/API/race mechanics only, not DPAPI, native GUI, installation or 4GB behavior.
No Windows acceptance claim is made. Ordinary evidence retention is seven days;
cleanup still requires a literal reviewed manifest.

## Proposed focused Windows follow-up — not authorized

The exact 45-node manifest is
`/workspace/costflow-c-fixes-20261001/windows-followup-manifest.json`:
four migration nodes, two adjacent deployment guards, ten navigation parameters,
profiles-small, eight UI race/authority cases, fourteen cancellation/network
cases, and six streaming/factory cases. Run each of the eight modules in its
own pytest process. Keep real Windows DPAPI and native PostgreSQL 17.11, Python
3.13.7, locked dependencies, clean source identity and empty PYTEST_ADDOPTS.
Reuse existing setup/preflight and exact JUnit validation. Require actual exit
codes, all 45 identities once, and zero failures/errors/skips; preserve failed
artifacts. Never apply the Linux diagnostic plugin.

Planning allowance is roughly 8–12 minutes, not a guarantee: the preceding hosted
Windows setup took 2m21s, these retained C nodes about 69 seconds, with additional
process startup and adjacent tests. Hard caps: Windows 20 minutes and a stdlib-only
aggregate 5 minutes. Two artifacts at most 50 MiB each, seven-day retention.
At the prior planning rates ($.010 Windows/$.006 Linux per rounded minute), maximum
compute is $.230 and storage $.006104, total $.236104. There is no authorized run,
retry, push, PR, main change, deployment or account/security/resource change.

Prior estimated cumulative cost is $.884009; retaining the $.50 buffer leaves
$.615991 of the original $2 planning allowance. Do not infer the actual bill from
timing API zeros. The user's 07:15 snapshot (27/2000 minutes, $0 net) predates most
of C; request updated settled usage alongside any future execution approval.
No assumption of free remaining quota or new model selection is made here.

Passing this focused set would not qualify all C or A/B. The stable repaired
candidate still needs complete retained A/B/C with exact accounting, the three
missing real-input A oracle fixtures, failure-ledger reconciliation, formal
application restore inputs, and separate Windows GUI/installation/4GB evidence.
Full C must not be rerun under the exhausted prior one-attempt approval.
