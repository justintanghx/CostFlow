# First components native attempt: nonzero psql, cleanup passed

Parent approved exactly one pure-synthetic run of frozen source
`03adcbfe508fb9515005ac0a564813a2eaefb20e`, tree
`c442c31bd4d927999975137b60720f9ed78ad6f1`. Before creation both the exact
activation ref and run collection were empty. Creation-only activation commit
`b803d33365b5723cfcfbbd1fac177510bafa397f`, tree
`50c61878a7116acb27e1b16120eeea7003029a0c`, changed only the workflow gate
and six source/review/budget fields; see [activation.diff](activation.diff)
and [activation.json](activation.json). Implementation and limits were unchanged.

[Run37190411989](https://github.com/justintanghx/CostFlow/actions/runs/37190411989),
attempt1, **completed/failure**. The single standard Ubuntu24.04 job ran
08:54:08–08:55:41 UTC on2026-10-04,93seconds within15minutes. Native qualification
returned exit2; bounded receipt validation and one-day upload succeeded.
No rerun, second activation, old-lane execution or production/server operation
followed. The creation event is consumed; preserve this ref, do not delete and
recreate it. The ordinary preparation workflow remains disabled.

## Independent terminal readback

The downloaded ZIP matched GitHub's SHA256
`1daf6f64e48dbfb7717faf0a55b930b3c98cb77434a5748ee64d83fddced6be9`:
2,238bytes, one member `receipt.json`. The immutable [receipt](receipt.json)
is11,323bytes, SHA256
`c594fb279b2c6614d1bad18b04a322076931006c30486da44e63dba77c16c902`.
Source/tree, image identity, scope, bounded bytes, case outcome and cleanup
were independently read; retained receipt validation also passed locally.
[run.json](run.json) preserves run/job/step times, artifact expiry and facts.
Artifact11298597038 expires2026-10-05T08:55:39Z. Raw dumps/globals/config,
private fixtures and credentials were not uploaded or committed.

| Layer | Actual result |
| --- | --- |
| Image/source | Exact accepted image ID verified after one bounded public pull. Fresh source seeded both DBs, captured native dumps/globals and source oracles. Source PGDATA measured48,849,700bytes within the256MiB fixture tmpfs. |
| `components_positive` | Blocked before the first successful pg_restore: helper exit2, `component_sql_execution_failed`, failure stage `restore_components`. No sequence injection, DB restore or files/final oracle acceptance. |
| Failure fixtures | Corrupt-secondary and late-oracle cases were not reached; fail-stop stopped the loop. Neither is qualified. |
| Cleanup | Positive helper reports `cleanup=passed`; subsequent exact-name absence checks and final `owned_container_cleanup=true` passed. Unknown identity was not deleted. |

The precise SQL statement, its subprocess exit code and stderr/SQLSTATE are
**not captured**. The frozen candidate hook did not attach the synthetic
command observer to helper commands; the retained helper maps every nonzero
component psql exit to the same error. Evidence narrows failure to component
SQL before the first pg_restore, which includes executor/global/oracle work,
and does not establish which statement failed or why. A nonzero Docker/psql
client result does not establish that SQL executed; connection/container/client
failure remains possible. CI logs independently
show controller exit2 but contain no omitted SQL error. Preserve this gap;
do not fabricate a SQLSTATE or claim a complete native pass.

The next preparation needs bounded synthetic-only helper SQL operation/exit
and stderr capture, plus evidence-backed repair, before a **new** parent review
can authorize another candidate. This record grants no retry or fix execution.
Handle the exact `exec -i CID psql` shape locally: the retained generic parser
would classify its CID as the tool and suppress psql stderr. Use a closed SQL
phase/ordinal or input hash, bounded allowlisted stderr and actual client return
code; never include executor query stdout/password values. Production helper
suppression and this frozen failed source remain unchanged.
The old accepted single-DB/decode/SIGKILL results remain unchanged and are not
repeated or relabeled as components evidence.

## Approved budget and lifecycle

[Parent authorization](parent-budget-authorization.json) binds reuse of the
previously actual-verified GitHub Free balance and existing $0 Stop Usage;
the parent reserved15 ordinary Linux minutes and the128KiB/1day artifact bound.
The legacy `FREE_STORAGE_BYTES_REMAINING=131072` field carries this explicitly
approved artifact reservation; it is **not** a new instantaneous free-storage
measurement or a conversion of GB-hours. No fresh billing API or account login
was performed and no current currency invoice is asserted. These parent
instructions supersede the proposal's requirement for a new storage-headroom
read. The retained native receipt's field naming is preserved unchanged.

Private synthetic output under
`/workspace/costflow-components-native-attempt-20261004` and the literal
downloaded ZIP expire2026-10-11T08:53:42.148521+00:00; directory0700/files0600.
Preserve exact literal cleanup review and the current preparation worktree
until owner merge/archive, then retire within24hours. Ephemeral runner teardown
is not observed. Saved e7a82530 and Python3.13.7 remain unchanged.

Native components, actual production data, secure offhost recovery and full
ten-service deployment remain unqualified. The256MiB fixture and512MiB current
diagnostic bounds are not production sizing policy; real data requires measured
PGDATA/WAL/index/file/stage budgets under its separately authorized operation.
