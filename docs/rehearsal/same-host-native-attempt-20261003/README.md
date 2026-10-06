# Single authorized native Supabase attempt — blocked

Parent approved the exact frozen preparation source
`6eeda785e527386524f3693d71ea705cf06b8048`, tree
`bc5628d752d096f4ca48511c331bb47e91f0b52d`, directly after reviewing the bounded
proposal. That approval explicitly waived the process note about waiting for an
integration-owner freeze; it authorized no main, integration or production change.

Activation branch: `cloud/same-host-recovery-qualify-20261003`.
Activation commit: `834ca38e79a75586dcadf38ca134abd932c55d69`, tree
`70639132fa7b892b5ce2aa51f3c48147fe2cb50e`.
Only the workflow name, disabled gate and exact frozen source/tree fields changed,
with an authorization record. Every existing guard stayed unchanged.

[Run 37141746691](https://github.com/justintanghx/CostFlow/actions/runs/37141746691)
completed on **attempt 1**, **failure**, 2026-10-03 17:46:31–17:48:01 UTC.
Only this workflow ran for the activation commit. The GitHub timing API reported
90,000 ms run duration and zero Ubuntu billable milliseconds; this is the timing
API observation, not a new account billing/currency review. The accepted $0 /
Stop usage Yes / 1,657.7-minute allowance was reused. There was no rerun or
resource-budget reduction.

| Stage | Actual evidence |
| --- | --- |
| Root storage and resource admission | Passed original guards; Docker driver overlay2; root, Docker, private state, source and receipt directories bound to the same device 2049. Exact live free-memory/free-disk values were not retained. |
| Single official image acquisition | One pull completed; exact pinned image ID passed; no retry or prune. |
| Actual Supabase source startup | Passed: server version 150008 and 37 synthetic rows checked, superuser role verified. |
| Isolation | Passed: network none, no ports, read-only root, no extra capabilities and retained resource/mount/startup checks. |
| Fixture dump / precheck / bounded decode preparation | Blocked with generic `ci_synthetic_operation_failed` after source startup and before `bounded_decode_bound_source` confirmation. Exact substep, exception class and errno were not retained. |
| Restored target source oracle | Not reached; no qualification. |
| SIGKILL controller / intrinsic expiry / loss cleanup | Not reached; no qualification. |
| Final exact-owned container cleanup | Passed; all expected exact run names absent. |
| Receipt validation and upload | Passed; one 2,444-byte receipt, 1,324-byte ZIP, one-day retention. |

The [unchanged raw receipt](receipt.json) has SHA-256
`0017ee0fa9c196166ec38cb1a6902ff0490e295be35c8a41126e6f2457419768`.
The downloaded artifact ZIP was verified against GitHub digest
`15eba6e89eb471ec974a8b0221d7908c94179fac739c8f997b4aeb140db35651` and contained
exactly one bounded `receipt.json`. [Run/job/artifact metadata](run.json) records
identities, steps and timing without temporary signed download URLs.

`plan.activation_disabled=true` inside the raw receipt describes the retained
preparation plan, not whether the workflow ran. The activation commit and run
identity provide the actual execution status. This historical receipt is not
rewritten to correct that label.

The generic error prevents a precise diagnosis or a provider-resource conclusion.
Any future candidate should retain a bounded constant phase/exception/errno and
the private precheck's sanitized failure code rather than classify every local
failure alike; it must keep the existing privacy and resource assertions. No
repair or second native run is authorized by this one-attempt approval.

The source startup/isolation result qualifies only this synthetic invocation.
Bounded decode plus actual target restore, controller-loss expiry/cleanup,
production archive coverage and the ten-container deployment/rollback remain
unqualified. Private synthetic fixtures and the image cache were left for the
ephemeral VM teardown; teardown itself was not observed. No production data,
credentials, server command, grant, migration, deployment or storage was used.
The preparation workflow remains disabled, and the activation branch's creation /
before-zero / attempt-one guards reject ordinary later pushes and reruns.

Ordinary private downloaded/test output expires 2026-10-10. Both task worktrees
remain pending review and must retire within 24 hours after merge/archive; no
broad cleanup or Docker prune is part of this work.
