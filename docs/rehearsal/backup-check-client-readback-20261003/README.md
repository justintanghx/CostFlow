# Actual command settings readback and fixed caller

The owner created **cmd-580w5nc8** and reported the separately attached
`CostFlowDotOpsBackupLocalCheck` policy at16:24:05UTC. Two bounded, authorized
`DescribeCommands` calls reached the existing Shanghai TAT endpoint. **No
InvokeCommand was sent.** The second read isolated the first read's body mismatch:

| Setting | Observed |
|---|---|
| Command/instance | cmd-580w5nc8 / lhins-aj1j9uqu |
| Name/type/user/cwd/timeout | costflow-backup-local-check-20261003 / SHELL / root / `/` /50 |
| Parameters/defaults/COS | disabled / verified empty / verified empty |
| Frozen body |11669B, SHA256 a579a1cfacb7ce3539d488303174eb0d926485a138c268c53ebf462a627a7f74 |
| Actual body |11668B, SHA256 9e7f628b321a0ba327cc132834de88cbdbde973fe6b7bff4a169261c5d8f5066 |
| Difference | exactly the final LF, byte11668; no other difference |

See [actual sanitized readback](actual-settings-readback.json). No body text,
credential value, backup data or business data is archived. The frozen helper,
command, CreateCommand input and qualification folder remain unchanged.

The [comparison](final-lf-comparison.json) proves identical embedded Python
bytes (`aa7130…`) and successful Bash syntax checks. The [native fixture](final-lf-native.json)
executed the EOF variant successfully using the already cached Ubuntu/Python3.10
image,128MiB/1CPU/32PIDs, no network/ports, rootfs read-only, all capabilities
dropped and an empty local Docker config. All production paths were absent;
output passed the complete schema validator and refused restore admission.
This establishes a narrowly reviewed wire difference; **it has not changed the
exact body acceptance rule or qualified production/TAT execution**. Restore the
exact saved Content through an owner-controlled path that preserves final LF,
or record explicit acceptance of the independently reviewed EOF wire variant
and bind the actual body/hash before invoking. D has neither modified the
command nor silently normalized readback.

## Caller and existing authority boundary

The [incremental policy](../../../deployment/server-reference/backup-check.incremental-policy.json)
contains only exact command/instance resources and the three required TAT
actions. It is a separate proposal; original policies/denies were not edited.
The [binding tool](../../../scripts/tencent_backup_command_binding.py) is offline
and renders exact IDs, poll filters and sanitized body/settings diagnosis.

[tencent_tat_backup_check.py](../../../scripts/tencent_tat_backup_check.py) reuses
the accepted report client's signed final-request guard, exact CA/TLS endpoint,
no redirects/netrc, zero HTTP/SDK invocation retries,64KiB response cap,90-second
process deadline and bounded poll budget. It supplies the new body/settings
and [closed8192-byte output validator](../../../scripts/tencent_tat_backup_output.py).
The optional internal binding/state parameters in the retained report script
preserve its old defaults; integration must reconcile that same canonical file
with the accepted `bccb5247…` report branch, rather than add another transport.
No new mediator is required by this workflow; this supersedes the frozen
proposal's stronger, unverified mediator prerequisite.

Default invocation accesses no SDK, credential values, network or ledger:

```text
python scripts/tencent_tat_backup_check.py
python scripts/tencent_backup_command_binding.py --command-id cmd-580w5nc8
```

The repository [activation template](../../../deployment/server-reference/backup-check.activation.template.json)
keeps read and execution gates disabled. Live activation is a new owner-private
0600 file at `/workspace/.costflow-ops-backup-check.activation.json`; read activation
here records this task's A/B approval, new association receipt and accepted
existing route. Actual SDK reads now prove that this environment reaches the
endpoint for DescribeCommands, without proving every Invoke/COS permission.
Do not infer a network failure is missing CAM permission.

`--live-settings` has one bounded read per explicit call and no submission or Invoke.
`--live-check` rereads settings before one submission and verifies command/task/
instance/document/exit/no-COS/output identity. Its designated new permanent lock
and fsynced ledger at `/workspace/.costflow-ops-backup-check` never use the old
report ledger or approval. Any reserved submission blocks another submission,
even after terminal success or an hour; no automatic retry/reset/resume follows
an uncertain invocation. The new empty, unconsumed ledger has now been prepared for this selected D worker;
its exact directory device/inode and worker reference are recorded in the private
read receipt. Execution gates remain false. Validate and accept persistence of
this exact state directory before execution. A copied receipt in a fresh
workspace cannot establish global one-shot enforcement.

The saved command uses root, and the TAT request API supports user/cwd/timeout/
COS overrides. The fixed caller rejects those fields in the final signed
request; ID-scoped CAM alone does not lock them. Existing effective no-COS and
credential-custody acceptance must apply to this worker. env-i/isolated Python
protect the body after startup; they do not qualify the agent or pre-shell
environment. The helper also requires root and resets cwd. These residuals
remain explicit acceptance items, not new infrastructure requests.

## Checks and next recovery prerequisites

[Focused JUnit](backup-check-client-tests.xml):340 passed,83 subtests, no skips,
including real pinned Tencent SDK signing through a mocked HTTP adapter with
all real sockets/netrc forbidden;10 SDK deprecation warnings. Public wheel
hashes were enforced in a separate side-load directory; saved Python3.13.7 and
the project venv were not changed. A subsequent empty-environment official
PyPI install into a new isolated venv failed DNS; it supplies no production/TAT
permission evidence. Independent source review found no material adapter code
blocker after preserving credential-aware construction error filtering.

An accepted precheck can supply fresh memory/swap/root observations, complete
selected-file SHA/header/stable-file flags, and selected script/cron identities.
It cannot supply decoded archive size/readability, PGDATA/WAL peak, source row/
role/file oracles, Docker backing-store/image identity, or production headroom
during a restore. Those remain prerequisite measurements and budget decisions.
No restore, destination transfer, encryption custody change, retention deletion,
deployment, migration, integration merge or CI activation occurred.

The separately gated [same-host diagnostic preparation](../../SAME_HOST_RESTORE_DIAGNOSTIC_PREPARATION.md) passed218 focused checks including retained restore/deploy/coverage contracts. Its unresolved template and real-image/decoder/controller-loss prerequisites still block production admission.
