# Actual 5467 run37359979149: deadline during final SDK removal

Parent's single [manual run37359979149](https://github.com/justintanghx/CostFlow/actions/runs/37359979149), job111931863465, used construction `5467e4e05e3462951a3506787dc3ec5d88998f8b` / tree `b8397c5e686b0b8e43f0309eaf58def4845d2a2f`, workflow375347383, attempt1, actor justintanghx, hosted ubuntu24.04. Parent browser confirmed all eight inputs against [the fresh packet](../ten-service-reviewed-packet-20261005/inputs.json), including evidence `bd0d3e873fba9fa87f6090e55a2df7fc42efa9a715e8233e0d12cebb5969facc`, reviewed18:45:45Z, conservative350 / 2MiB / true. API run/job metadata do not independently expose all inputs.

The actual job entered **18:58:29Z**, before19:20:45Z full-ceiling entry gate. Run created18:58:22Z, job completed19:00:08Z, run updated terminal failure19:00:09Z. Job99seconds and run107seconds are observed durations, not a provider billing charge. Parent alone replaces its new25/2MiB reservation with verified actual usage. D does not create/reconcile another ledger row.

Gate, both immutable checkouts, Python3.13.7 and bootstrap succeeded. Capacity step ran18:59:03Z–19:00:03Z and failed; serial acquisition/runtime was skipped. Diagnostics and summary upload succeeded; terminal acceptance failed. [run-metadata.json](run-metadata.json) retains selected read-only API fields and artifact identities.

The original **fixed reason is `early_capacity_inventory_deadline`**, stage capacity_preparation, exception TimeoutError, errno null. [summary.json](summary.json) is the original sanitized artifact byte-for-byte. [failure-analysis.json](failure-analysis.json) derives the numerical readback and keeps evidence separate from inference.

Preflight of all11 direct SDK children completed: **311,347 entries /11,781,824,512 allocated bytes**. The first10 were deleted. Last child `platforms`: **253,339 entries /2,822,385,664 allocated bytes**, maximum depth4, captured metadata recheck true, status removal_pending. pending_children=1; capture_removed is absent. The last evidenced checkpoint is after the captured platforms metadata check and before completed removal. The timeout therefore occurred in its final removal interval. The sanitized record does not identify the precise interrupted syscall. [Checkpoint timings](checkpoint-timeline.json) map fixed logs to reviewed code: all preflight50.9598448seconds, platforms first preflight44.0796754seconds, first10 capture/recheck/deletion4.9489236seconds, platforms captured recheck2.8049990seconds. These are code-derived intervals, not explicit per-operation native telemetry. Finally only closes descriptors; no capture rollback or residual removal is performed. It does not establish a new descriptor, namespace-completeness, permission or whole-chain time failure.

| Observed capacity | Value |
| --- | ---: |
| Whole-chain seconds remaining at entry / required | 1407 /1170 |
| Separate SDK budget recorded / maximum alarm | 59 /60 seconds |
| Root free before | 13,143,973,888 B |
| Root free final | 22,253,981,696 B |
| Root preparation target | 21,541,945,344 B |
| Final above target | 712,036,352 B |
| SDK controller address space | 268,435,456 B |
| Host available memory upper bound / required | 7,274,061,824 /4,764,729,344 B |
| Host CPU upper bound / required | 2000 /2000 millicores |

Root and ancestors are evidenced preserved. Final root free exceeds the target, but the pending child/capture means **SDK cleanup did not qualify**; capacity cannot be admitted from free bytes alone. Public cleanup complete has the explicit scope “no image or container mutation admitted.” It does not assert absence of the SDK capture or complete ten-service cleanup. Effective cgroup memory/CPU admission remains deferred. Existing /mnt shares the root device and was not used for admission.

The verified first10 account for58,008 entries and8,959,438,848 allocated bytes. Excluding direct directory blocks gives **8,959,406,080 B** conservative reclaim and a predicted root margin **561,434,624 B** above target. This is an inspectable planning fact, not approval to skip pending capture cleanup, modify the selected scope, relax a deadline or launch again. The tested owned99,482-entry fixture did not measure this runner's311,347-entry full scan/capture/deletion workload; its FD/memory proof was not a hosted I/O timing qualification.

No PG/vendor acquisition, ten containers, SQL/business/auth/TLS/retention oracle or full-stack cleanup executed. Native ten-service and production-recovery qualification remain false; production_calls0. D made only read-only run/jobs/artifact/log/download requests, with no dispatch, retry, rerun, cancellation, server call or automatic code change.

Artifact11366252542, ZIP2199B, SHA256 `bd65b28ec1015d568e0d3a3d0358b07d508cfa40c66696c6467ffade69aa7d10`; expires2026-10-06T19:00:04Z. Only summary.json is present,10416B, SHA256 `c34c9cec76aee78d997e75f21cce2c753b0b6a084a87194f248b078feaad5cd1`. [public-terminal-diagnostics.txt](public-terminal-diagnostics.txt) retains only the three fixed final reason lines. No raw logs, temporary signed download URL, credentials or SDK leaf manifest is published. [validation.json](validation.json) seals bindings and exact readback assertions; no full suite is rerun for documentation.

[Minimal whole-capacity proposal](capacity-plan.md) uses fresh sufficient-subset planning and a shared deadline within the existing25-minute job. Proposal only: no implementation or next Actions run.
