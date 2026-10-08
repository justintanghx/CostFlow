# ca202e manual trial delivery packet — 2026-10-05

**Delivery only; this workstream must not dispatch.** The target is the existing
manual workflow at the already reviewed ca202e ref. This documentation branch
does not change its code, workflow, source, helpers or eight-input schema. No
wrapper, activation commit, retry, extra runner, production access or main edit
is added. Integration owns final scope/accounting checks and any one-shot trial.

## Exact target

| Item | Immutable value |
|---|---|
| Repository | `justintanghx/CostFlow` |
| Full dispatch ref | `refs/heads/prep/cloud-ten-android-content-20261005` |
| Expected ref HEAD / construction SHA | `ca202e437dd73aea188e0489dad638715f5a0729` |
| Construction tree | `61236613ecfad3e204c11324f79f287b3a8844c9` |
| Workflow | `.github/workflows/ten-service-cloud-rehearsal.yml` |
| Workflow file SHA256 | `5057bd2e05fd43395c54ef82489c5949706eb829d6d6c46578b2fef72141e4dc` |
| Workflow Git blob | `a5c874dfa3758093169d78d589082157979eb32d` |
| Frozen runtime source | `ff1d62e24aefba6628045578da85ff3fa3c32a06` |
| Frozen source tree | `1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a` |

The machine-readable [packet](packet.json) binds construction controller and
inventory helper hashes, source executor/recovery/owner/image-manifest hashes,
the seven fixed external image refs/config IDs, runner/caps and scope caveats.
Controller imports the inventory helper from the same `control` checkout;
runtime imports resolve from the separate exact `source` checkout. Bootstrap
also checks both checkout HEADs and the source tree. No helper/source file is
borrowed from the packet branch. Recheck the target ref immediately before any
dispatch; a different head/tree/workflow/helper byte set needs a new review.

The remote target HEAD and local immutable file hashes were actually read back.
A harmless read-only GitHub workflow metadata lookup returned `Forbidden`; this
workstream did not resolve numeric workflow ID/state or retry through another
credential route. The existing file identifier above is the delivery selector;
the integration owner must verify its known workflow identity through its own
authorized route.

## Eight inputs, current budget and freshness

[inputs.template.json](inputs.template.json) has the exact eight existing keys.
Only two values are intentionally unset: the SHA256 of the parent's **fresh
private official budget/hard-stop evidence**, and integration's floored included
minutes available after its current ledger reconciliation. Do not replace the
evidence hash with this packet's hash or a synthetic proof. Do not use an older
budget snapshot. The storage input reserves **2MiB = 2,097,152 bytes** for this
job; integration must confirm that amount remains included and available.

Parent reports666.7 included minutes at15:46UTC and zero-dollar hard stop at
15:47UTC. The supplied freshness cutoff16:46:16 implies reviewed timestamp
`2026-10-05T15:46:16Z`; integration must bind that exact timestamp to the actual
private evidence or replace it with a newer official review. The workstream
does not independently assert the provider balance or supply the private hash.

Use the latest snapshot once. If `U` is only the portion of the actual202 CI
minutes **not yet reflected** in666.7, then:

```text
0 <= U <= 202
available before this trial = 666.7 - build80 - sign70 - U = 516.7 - U
headroom after reserving this trial25 once = 491.7 - U
```

For the conservative case where all202 are still unposted, those are314.7
minutes available before the trial and289.7 after its reservation. If CI usage
is already reflected, do not subtract it again. The template minutes value is
the integer floor of integration's available balance **before** this trial's
25-minute reservation; require at least25 and record this reservation once in
the unified ledger. Current build/sign/CI usage can change the arithmetic;
integration owns that reconciliation. No allowance is read from old trials.

Actual clock read at16:01:24UTC left44m52s before16:46:16; a later read at16:04:52
still left41m24s. A proposed16:10 job entry plus the25-minute ceiling ends16:35
inside the window. To keep even the
whole25-minute ceiling fresh, actual job entry must be no later than
**16:21:16UTC**. Queue latency is unmeasured. All controller modes, including
always-step recovery/report, recheck the one-hour review, so start early enough
for finalization. If the queue/start slips past the conservative cutoff, refresh
official evidence and the two budget fields; this is not authority for a retry.

## Scope reconciliation before dispatch

ca202e SDK preparation has **zero sudo/ACL/chmod/chown** operations and keeps
Android/SDK root identities. The existing workflow's first gate still invokes
`sudo --non-interactive install` **twice**, creating only the literal run-owned
`/srv/costflow-ten-ci-<run-id>` and `/srv/costflow-staging` private directories.
That step is unchanged from the reviewed workflow. This packet cannot certify
the entire workflow as zero-sudo. Integration must reconcile the parent's
"no sudo" scope: SDK cleanup meets it; a literal whole-workflow prohibition
does not. Do not silently dispatch under the latter interpretation. No workflow
edit or extra privilege is proposed in this packet.

The sole possible trial is a standard temporary hostedUbuntu24 Linux/x64 job,
first attempt, maximum25 included Linux minutes, max incremental USD0, existing
manual workflow/concurrency, separate immutable construction/source checkouts,
and current2MiB artifact reservation. It may touch only reviewed unused SDK
contents and current-run synthetic Docker/files/runtime resources. No Tencent
server, credentials/business data, production backup/restore/deploy/rollback,
keys/grants/storage purchase, main/integration rewrite, parallel production
load, retries or broad prune is in scope.

## Actual admission and outputs

Finish existing canonical Python3.13.7 and binary-only native bootstrap before
capacity readback; require the successful bootstrap marker. If freshly measured
root free space already reaches **21,541,945,344 bytes (20GiB+64MiB)**, never
access SDK. Otherwise fixed-path identity/mount/package/ownership/effective
permissions and default30,000 entries per direct child must all verify before
deletion. Fresh free space plus conservative reclaim must reach the target,
and actual post-cleanup free space must independently reach it. Any failure
blocks, with no privilege repair, alternate cleanup or automatic SDK resume.

Immediately before exact PG acquisition require actual **20GiB**, COW/same
filesystem,4,544MiB effective memory, complete CPU hierarchy with2,000millicores,
and at least1,170s remaining. Frozen13GiB post-PG,9GiB runtime,8GiB floor and
separate5/5/1/1GiB phase guards remain. Seven external immutable refs/config IDs
come from the bound source manifest; actual pull/inspect must match those IDs.
Application images are built serially from that frozen source and current-run
identities, with the retained dependency/source/argv/image-size checks.

| Bound | ca202e value |
|---|---:|
| Job / internal absolute ceiling |25min /24min |
| Bootstrap step |3min |
| Capacity wrapper / internal alarm budget |2min /60s maximum |
| SDK controller address space after read-only Docker entry |256MiB hard |
| Public receipt writer / final public payload |48KiB /64KiB maximum |
| Early Docker stdout/stderr capture |64KiB each |
| Ordinary Docker combined private output |strictly below64KiB |
| Git/archive private output |strictly below64MiB |
| Artifact allowance reserved for this trial |2MiB |
| Upload |only `summary.json`, retention1day, compression9 |

The artifact reservation is allowance for the included storage check, not
permission to upload a2MiB dump. No production dump or SDK per-leaf manifest is
uploaded. Normal bootstrap job logs are not included in the64KiB artifact cap.
The existing always-step performs read-only capacity finalization and owned
runtime recovery; terminal success requires all three steps successful, native
ten-service qualification, complete owned cleanup, actual capacity, no pending
SDK children and preserved SDK root/removed capture if reclamation occurred.

## Evidence and end state

The [implementation evidence](../ten-service-sdk-content-20261005/README.md)
contains241 focused passes, final2 workflow passes,68 static checks and the
native UID1000 preserved-root fixture. Parent separately reports C's independent
approval with48 passes and929,792 bytes of real fixture free-space increase;
that is parent-reported independent evidence, not rerun or repackaged here.
Both small-fixture results still model hosted admission/capacity. Actual hosted
SDK size/permissions/time,20GiB capacity readback and full ten-service
restore/migration/rollback qualification remain unknown until the owner trial.

This packet is published on a documentation-only normal preparation branch;
the actual target ref staysca202e. No Actions dispatch, real SDK access or
production mutation was performed. Packet hashes/static checks are in
[validation.json](validation.json); no full suite is rerun for these documents.
