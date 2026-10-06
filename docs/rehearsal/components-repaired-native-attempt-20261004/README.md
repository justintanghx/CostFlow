# Repaired native component attempt: primary restore blocked

2026-10-04. The one newly approved native attempt completed **failure**, with all
three cases independently collected and owned cleanup passed. This archive is
terminal evidence, not retry authority. No source fix, rerun, production action
or old native lane repeat is performed after the failure.

[Run37192560292](https://github.com/justintanghx/CostFlow/actions/runs/37192560292),
attempt1, job111407645499 used the standard `ubuntu-24.04` runner. The job ran
09:33:52–09:35:46UTC (114seconds); qualification exited2, while receipt validation
and the one-day artifact upload succeeded. [run.json](run.json) preserves the
connected terminal run/job/step/artifact readback. Source was frozen
`68209153638ae31d018d8bfae7e7704eb3f8f9a9`, tree
`d240176d66eef5c569d1adaf7d8b77907040df93`; activation was
`59373257785b6d706dce2c6c6801c19554b86675`, tree
`6a1cc8024570ce795e9be4be45c38734181f3b26`, at
`refs/heads/cloud/same-host-components-repaired-20261004`.

## Exact activation and unchanged limits

Fresh remote-ref and connected-run reads returned absent/zero before one atomic,
creation-only push. [preactivation.json](preactivation.json),
[activation.json](activation.json), [activation.diff](activation.diff) and
[activation-review.json](activation-review.json) bind that operation. Only seven
lines in the existing workflow changed: remove the disabled gate and fill six
frozen-source/review/reservation values. The preparation workflow remains
hard-disabled. The consumed activation ref is preserved unchanged; no attempt2,
branch recreation, dispatch or automatic retry occurs.

The [parent authorization](parent-budget-authorization.json) reserves15 standard
Linux minutes and128KiB of public structured result for one day, under the
parent-reaffirmed existing free allowance/$0 Stop settings. No billing read,
new instantaneous-storage measurement, GB-hour conversion, budget change or
paid resource is asserted. Actual duration/ZIP size are execution observations,
not a new billing statement. Artifact upload succeeded without any
quota/insufficiency error.

One public image pull occurred and the exact accepted image ID passed. The
existing1CPU/768MiB/no swap container,256MiB PGDATA and8MiB file tmpfs bounds,
source/target network-none, no published ports and serial-container scheduling
were retained. Observed source PGDATA was48,849,714bytes. No completed target
restore or target peak-size measurement is accepted from this failure.

## Actual SQL and case terminals

[receipt.json](receipt.json) is the exact uploaded39046-byte receipt, SHA256
`bf75e549fb57382d5e74b572ddcb8fa19ccfbd8ca02a8afd7702221b760e07f9`.
Its nonrolling SQL journal retains33 events (10847bytes of compact JSON), with
stable stage/op/case, actual client return code and observed SQLSTATE. Ten old
rolling command events were dropped within their bound; no SQL journal entry
was evicted. The receipt remains below64KiB.

All three fresh targets passed native role verification, corrected executor
fingerprints before/after globals, globals SQL, its independent oracle and
standalone createdb. Advancement to the restore step supports the checked
fingerprint/oracle comparisons; a return code alone is not an oracle match.
Each then failed the **first** database's real pg_restore:

| Case | Actual boundary | Intended case boundary | Cleanup |
| --- | --- | --- | --- |
| `components_positive` | `database/restore_dump`, DB ordinal1, client exit1 | No completed DB restore, sequence replay, files or final DB oracles. | Helper passed; exact owned absence/reserve verified. |
| `corrupt_secondary_dump` | Same primary restore failure, client exit1 | Corrupt secondary dump was never reached; this is not its negative-test pass. | Helper passed; exact owned absence/reserve verified. |
| `late_primary_oracle_drift` | Same primary restore failure, client exit1 | Late drift injection/final mismatch was never reached; this is not its negative-test pass. | Helper passed; exact owned absence/reserve verified. |

Each actual653-byte, untruncated synthetic stderr says
`function graphql_public.graphql(text, text, jsonb, jsonb) does not exist`,
while restoring ACL `GRANT ALL ON FUNCTION ...` to the existing bootstrap roles
`postgres`, `anon`, `authenticated` and `service_role`. The exact statements are
in the receipt. pg_restore did **not** report a SQLSTATE, so it remains null;
none is inferred from the error text. Owners/ACLs were preserved and
`--exit-on-error` remained enabled. No ACL/owner/schema filter or ignore-error
change was made to force success.

The raw per-case `error_code=ci_native_*` describes the controller's failed
expectation. Actual helper stage/client facts are in `component_failure` and
the journal. The overall receipt is `blocked/ci_component_case_expectation_failed`.
The three cases have zero completed pg_restore targets and zero sequence/late
injections. Because pg_restore was not run in a single transaction, objects or
data may have been restored before its stop; this receipt does not claim zero
partial writes in the disposable target. Exact owned container cleanup removed
the targets.

Final `owned_container_cleanup=true` and all case cleanup/absence/reserve flags
passed. The [independent terminal review](independent-terminal-review.json)
verified receipt/ZIP hashes, all case SQL/client facts and retained rm/ps success;
independent connected job/step reads agree with the terminal metadata. Ephemeral
VM and private-file teardown remain explicitly **unobserved**.

## Remaining gate

The [executor catalog repair and local PG17 tests](../components-sql-repair-20261004/README.md)
remain valid evidence for that defect; this run advances past it on the pinned
Supabase15 image. Full component restore still fails the image/bootstrap-to-fresh
DB adaptation contract. The error establishes a missing target routine at ACL
replay; its source extension membership, dump TOC/definition and target bootstrap
cause are not available in this text-only artifact. Do not invent a root cause
or install a stub routine from the error alone.

The next narrow preparation is to inspect the source routine/extension membership
and actual custom-dump TOC against the same pinned image's bootstrap definitions,
then review the exact target adaptation through the retained helper. Preserve
complete dumps, owner/ACL/security/migration oracles and mapped DB identity.
The intended negative probes, file restoration and final DB/sequence oracles
need their own later accepted native run after that repair; this consumed
approval grants no retry. Keep helper failures distinct from controller
expectations in any later diagnostic revision.

No production credentials/data, Lighthouse call, grants, keys, new destination,
storage or paid resource were used. Real production recovery, ten-service startup,
private encrypted destination/custody/retention and pre-service migration ledger
acceptance remain gates in
[OWNER_RECOVERY_SETUP.md](../../../deployment/server-reference/OWNER_RECOVERY_SETUP.md).
Neither this failure nor local PG17 checks qualify those gates.

Only `receipt.json` was uploaded. Artifact11298529171 ZIP was3802bytes, SHA256
`3c9c901ba8e5fc2c42577fd0c565e190a4397bb65e6d2a60c4fb8f179184d490`,
expires2026-10-05T09:35:43UTC. No dump, raw globals, config, archive or credential
was uploaded. Ordinary private download/activation output is0700/0600 under
`/workspace/costflow-components-repaired-native-attempt-20261004` plus the literal
attachment path in [validation.json](validation.json), expires2026-10-11T09:33:00.687434UTC.
Cleanup requires the literal reviewed manifest. Saved e7a82530/Python3.13.7 and
historical receipts remain unchanged. Archive publication uses only the normal
preparation branch; integration is reserved for its owner.
