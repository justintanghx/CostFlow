# Measured entry capacity is an SDK no-op

Prep branch `prep/cloud-ten-capacity-noop-20261005`, parent
`59c1807729fd886a3f68d981acf3b61ffaea61d8`, tree
`0032ba24328119c6dc3a3f8bcdfa81e21e8eb29a`. Final commit/tree are reported
after publication. All new D hosted experiments remain paused. This repair
does not create a workflow, platform, permission, resource, dispatch or retry.

The actual [run37324072993](https://github.com/justintanghx/CostFlow/actions/runs/37324072993)
had14,267,363,328entry-free bytes, above13GiB (13,958,643,712bytes), and a
successful real Docker info. Nevertheless the old wrapper sought18.5GiB,
inventoried all three NDKs, selected28,581entries and stopped at
`sdk_plan_bound`. The [unaltered original receipt](../ten-service-plan-bound-readback-20261005/observed-run-summary.json)
and [full readback](../ten-service-plan-bound-readback-20261005/README.md) are
preserved. No deletion happened; its combined private-plan/compressed-proof
refusal does not identify either actual size. This change makes no new claim
about that unobserved subcondition.

The cause is the eager18.5GiB target:13GiB required by a later gate plus a
possible5GiB PG acquisition increment and512MiB setup allowance. It treated
speculative later consumption as an observed current cleanup need. Exact PG
cache presence and actual next-phase growth were not known at that early step.

The runtime change is five diff lines: the target is now the actual13GiB entry
gate, and the receipt explicitly records `reclamation_required` and a fixed
reason. At or above13GiB, preparation returns `prepared` without opening SDK,
reading package identity, scanning rows, choosing candidates, constructing a
plan/journal or deleting anything. Below13GiB, only the measured entry deficit
can reach the already-reviewed literal cleanup;64MiB metadata allowance and
all existing60s/256MiB/entry/manifest/ownership/ancestor guards remain. No limit
is raised, and no late SDK cleanup is added.

## Reviewed execution order and budgets

| Stage | Actual gate and bound | Effect of this repair |
| --- | --- | --- |
| Before Python/dependencies |13GiB measured entry;8GiB reserve; host upper bounds;60s capacity window | SDK no-op when entry is sufficient |
| Before PG |13GiB plus full memory/CPU/COW/source/time/cost gate;5GiB added peak; live8GiB/1GiB reserves | Unchanged; fresh read after setup |
| Exact PG | `pull()` inspects immutable reference/ID first; cache hit returns without pull | Unchanged; no assumed PG cost for cache hit |
| After PG / before vendors/builds | Fresh frozen observer/plan requires13GiB =8GiB reserve + independent5GiB serial phase peak | Unchanged; insufficient actual read stops before remaining pulls |
| After serial / before runtime |9GiB =8GiB reserve +1GiB runtime peak; source/time/memory/CPU/image gates | Unchanged |
| Cleanup | Shared90s deadline, live8GiB/1GiB reserves,1GiB added peak, exact owned images/files | Unchanged; baseline PG cache is preserved |

The two13GiB reads do not mean a26GiB reservation or a repeated PG pull. The
current source assigns separate5GiB peaks to PG and serial acquisition. With
entry13.29GiB, a PG cache hit can preserve that capacity; an actual PG download
can leave less than13GiB and correctly block the next phase. The no-op cannot
promise the whole chain fits. Removing the post-PG gate or sharing its peak
would require changing the frozen source admission/sample contract; neither
is done here. None of the three failed hosted receipts contains an actual
post-PG measurement, so later resource fit remains unknown. New cloud runs
are paused rather than used to discover another speculative adjustment.

## Existing-framework reproductions

[Focused JUnit](focused-junit.xml) records230passed/40deselected:
69cloud,40cleanup,27CPU,88retained ten-service and6storage cases. Four added
cases extend the existing fixtures; no new test runner/platform or stack.
[Model readbacks](capacity-model-readbacks.json) retain their outcomes.

1. Replay the actual entry-byte count. Preparation succeeds; SDK callbacks
   would fail the test if reached. Invalid synthetic package metadata remains
   unread, payloads unchanged, candidates/selection empty, no plan/manifest.
2. Exactly13GiB has the same no-op behavior.
3. Through `prepare_capacity` then real `run`/`Acquisition.execute`, an exact
   cached PG is never pulled; subsequent modeled vendor/build/runtime route
   completes and cleanup preserves both baseline images.
4. Through the same entry and controller, modeled PG growth of3GiB leaves
   11,046,137,856bytes. The real frozen `ten_service_plan` rejects capacity
   before any other pull; real controller cleanup removes only its modeled PG,
   preserves the baseline, and does not claim qualification.

Docker commands, source/host authority, capacities and native runtime callbacks
in these four cases are explicit models. Entry/controller/plan/owned cleanup
code, ordinary filesystem checks and sampler clock/deadline behavior are real.
Actual native ten-service qualification is false throughout this evidence.
The existing real read-only Docker/limit cases also pass in the focused suite.
The first two added chain cases exposed the old fixture's1300s deadline, which
is insufficient for the actual early1170+180s margin. They were corrected to
the legitimate1440s window; no time guard changed. Final four-path check passes
with `/tmp` fixtures choosing real root-device directories as required.

Ruff, compile,3.12 syntax, workflow contract and whitespace pass. No workflow,
frozen runtime source or image identity change. Source remains
`ff1d62e24aefba6628045578da85ff3fa3c32a06`, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`; saved e7a82530/native3.13.7 remain
unchanged. No full product/provider/native rerun, Docker mutation, SDK access
on a hosted VM, production read/write, main/integration change or paid spend.
Task output expires2026-10-12. No generated costflow documentation is required
for this scripts/tests/manual-runbook change. Remaining qualification barriers
are actual post-bootstrap/PG/serial/runtime resources and full SQL/worker/TLS/
cleanup readback; production recovery remains unqualified and unauthorized.
