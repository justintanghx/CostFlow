# Template0 native execution succeeded; receipt acceptance failed

2026-10-04. The single authorized attempt is consumed. The component
qualification command succeeded, but the workflow failed in receipt validation
and uploaded **no artifact**. This is useful native execution evidence with a
material custody gap; pipeline/evidence acceptance remains blocked. No retry,
production access or older lane rerun was performed.

[Run37195408031](https://github.com/justintanghx/CostFlow/actions/runs/37195408031),
attempt1, job111416123573 ran on standard `ubuntu-24.04` from
10:27:13–10:29:27UTC, **134seconds**. [run.json](run.json) records the terminal
connected readback: qualification success, receipt validation failure, artifact
upload skipped, artifact list empty. The source was
`d173806ac892040542205d6d73c7b28f26150266`, tree
`a83eadc615438b40c8d3607c36c65ca39bc0c42e`; activation was
`b2dd1bb0cb32b606761f8f715eaca757c7306ccb`, tree
`fee11488bc1af26613578666c51759a06bd8d7c0`.

## Actual observations and their limits

The [job-log observation](job-log-observation.json) binds the complete privately
saved job log and records its actual traceback:
`receipt_sql_operation_contract`, at frozen validator line439. The log contains
no receipt payload. There is no receipt/dump/TOC artifact to recover. Specific
bootstrap catalog values, three dump/TOC hashes/counts/selected lines, per-step
SQLSTATE/stderr/return codes, capacity and detailed cleanup records are therefore
**unavailable**. They must not be filled from PG17 surrogates or inferred image
versions. Runner-private file disposal and VM teardown were not observed.

Frozen `main` returns0 only for a passed receipt. The validator reached the SQL
journal loop after its preceding passed-check, clean-baseline, catalog and TOC
gates. These establish the following **control-flow inferences**, rather than
recovered individual receipt values; [evidence-limits.json](evidence-limits.json)
keeps that distinction explicit:

| Case | Checks implied by the successful qualification and preceding validator gates |
| --- | --- |
| components_positive | Helper exit0; two databases, six file members, two sequence drift/replay probes and all named final checks accepted |
| corrupt_secondary_dump | Helper exit2 with `component_database_restore_failed`; only primary target had restored before corruption; expected failure accepted |
| late_primary_oracle_drift | Helper exit2 with `component_independent_oracle_mismatch`; late drift injection and expected failure accepted |

Each case's owned cleanup/reserve check and final owned-container cleanup flag
also passed the preceding validator gates. Both clean source baselines and their
zero GraphQL TOC counts were checked. All three bounded TOC summaries and the
bootstrap catalog satisfied their closed validators. Their **actual contents**
remain unavailable. The process exercised the components route; this does not
provide a complete auditable native qualification or production extension
coverage, real-data recovery, offhost custody, migrations or ten-service startup.

## Root cause and narrow offline repair

The frozen source recorded `source_template0_baseline`, but the journal reader
requires `[a-z_]{1,48}`. Its `0` is rejected. The previous representative journal
used generic source labels, and the complete-passed-receipt regression used an
empty journal, so neither connected actual producer labels to the validator.
This defect was missed by the earlier suites and independent reviews.

The new regression extracts literal operation/stage labels from the actual
native producer and submits them in a complete passed receipt. Before repair it
reproduced the same `receipt_sql_operation_contract` failure. The
[candidate](../../../tests/native_same_host_components_recovery.py) changes
only the producer label to `source_clean_baseline`; SQL, template0 creation,
owner/ACL/security oracles and the strict validator remain unchanged. The test
then passes and still verifies that the old numeric label is rejected.

All81 focused offline tests pass, plus Ruff and three-file compile. There is no
new real-PG or native run after repair. The earlier eight actual PG17 tests
remain separate retained evidence. [validation.json](validation.json) binds
the repaired source, reproducer, final JUnit, archived observations and links.
The disabled preparation workflow remains unchanged. A future native execution
needs separate exact-source authorization; this consumed attempt grants none.

## Activation, budget and lifecycle

The parent authorized the same unconsumed b578 attempt and expressly permitted
necessary pre-run offline repairs with exact differences reported. The
[ownerless-TOC repair](../components-ownerless-toc-repair-20261004/README.md)
changed one parser line, added three owner-format regressions and three evidence
files. Its exact d173 source/tree and difference were reported before activation.
[parent-budget-authorization.json](parent-budget-authorization.json) preserves
the original b578 binding and this conditional correction authority.

Fresh reads returned ref absent/run0 before one atomic creation-only push.
[preactivation.json](preactivation.json), [activation.json](activation.json),
[activation.diff](activation.diff) and [activation-review.json](activation-review.json)
bind the independently reviewed seven-line activation. The consumed
`refs/heads/cloud/same-host-components-template0-20261004` is preserved unchanged;
no attempt2, dispatch, branch recreation or automatic retry occurs. The earlier
unpushed b578 activation remains local historical preparation state.

The existing parent reservation was15 standard Linux minutes,128KiB/one-day
artifact and $0. Actual job duration was134seconds; artifact count was0. No new
billing/storage snapshot, GB-hour conversion, budget-setting change, account,
key, grant, server invocation or paid resource is asserted or created. The
fixed image, one serial1CPU/768MiB/no-swap container and256MiB PGDATA/8MiB file
limits were unchanged; actual capacity measurements were lost with the receipt.

Full API/log/JUnit files remain private0700/0600 ordinary outputs with seven-day
expiry. The clean preparation worktree remains for integration-owner review.
The activation worktree is retired only after terminal review and preparation
publication, using its literal reviewed manifest; local/remote historical refs
remain intact. Saved e7a82530/Python3.13.7, production helper/runtime and accepted
single-DB base are preserved. Production gates and owner-selected encrypted
offhost destination/custody remain pending.
