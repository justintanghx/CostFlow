# Actual manual-run admission diagnosis

Prep branch `prep/cloud-ten-admission-diagnostics-20261005`, parent
`6e8f65b53411866f60542ac697e3e0ad36a58b96`. Immutable runtime source remains
`ff1d62e24aefba6628045578da85ff3fa3c32a06`, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`. Construction commit/tree are
reported after publication. This prep does not dispatch or change integration,
main, product PR, production, grants, keys, storage or paid resources.

The real [run37307320026](https://github.com/justintanghx/CostFlow/actions/runs/37307320026),
job111754037521, stopped in `--execute` at preflight. GitHub artifact11344641124
is an888byte ZIP containing only `summary.json`. Downloaded ZIP SHA-256:
`2c427fc072e175c1c401b30214caa2d2e724cbfef31e36aebcfd6710b9da3081`.
[The original safe summary](observed-run-summary.json) is byte-for-byte preserved;
SHA-256 `e9d5270a47173e28119f0babd2dc2f2c2ac1e96f2f3519c8bc9d7d5da3d53be0`.
No raw job logs, signed download URL, environment or provider output is saved.
The run records main head916c85b88e7fe1d364d134a846fb624272cb1c58 and runner
Ubuntu24.04/20260927.320.1; those refs were only read.

| Observation | Result |
| --- | --- |
| Original failure / stage | `initial_disk_or_time_budget_insufficient` / `preflight` |
| Cleanup minimum root available |13,146,099,712bytes =12.243259GiB |
| Required initial root available |13,958,643,712bytes =13GiB |
| Disk deficit |812,544,000bytes; disk independently rejects admission |
| Entry bytes / seconds |Not recorded by the old controller; no exact values inferred |
| Acquisition / native runtime |No image acquisition admitted; runtime absent |
| Cleanup / image removal |Complete /0removed; no image mutation admitted |
| Native ten-service / production qualification |False / false |

The resource rejection is correct. The diagnostic defect was the combined
disk/time code, empty entry observations on refusal and silent stdout. The
wrapper now saves actual entry reads before testing the corresponding gates,
splits disk/time refusal, and prints a bounded numeric/fixed-code diagnostic.
It records CPU/memory only if those reads are reached. Thresholds, pinned
images, source review, acquisition/runtime oracles, cleanup and zero-spend
checks are unchanged. Recovery retains the original fixed failure/stage and
numeric entry values when replacing an incomplete report; prior cleanup
faults remain latched and no recovery promotes qualification.

[Focused JUnit](focused-junit.xml) records183passed/40deselected:38cleanup,
30cloud adapter,27CPU hierarchy and88retained ten-service cases. Seven new
preflight cases cover the real observed disk value, one-byte disk boundary,
insufficient time, memory, unknown/insufficient CPU and non-COW driver. They
invoke the actual controller and cleanup with explicit model Docker/capacity
inputs, prove no inventory/pull/build/runtime is reached and check stdout and
receipt values. They do not qualify actual hosted resource capacity.

A real local Python3.13.7 CLI subprocess invokes `--execute` with no hosted
authority. It exits2, prints `existing_manual_hosted_job_required`, writes the
blocked summary and does not echo private paths. This validates the actual CLI
terminal without impersonating a hosted job or launching Docker. The existing
real TERM-ignoring owned ELF child test also passes. No native provider/full
ten-service or tiny Docker fixture rerun was necessary for this diagnostic edit.
Ruff, source compilation, manual-workflow structure and `git diff --check` pass.
Saved e7a82530/Python3.13.7 and the existing Docker baseline are unchanged.

The [canonical runbook](../../../deployment/server-reference/TEN_SERVICE_MANUAL_WORKFLOW.md#observed-refusal-and-existing-zero-spend-capacity-route)
describes the existing $0 route: bounded read-only inventory of the unused
official `/usr/local/lib/android/sdk`, owner-reviewed literal file/empty-dir
deletion manifest, bounded reclamation on the same ephemeral standard VM, then
all fresh original gates. No SDK deletion, broad prune, new runner/disk,
daemon change or automatic dispatch is implemented. Official image inventory
confirms SDK presence, but this real artifact does not measure its allocated
bytes. Current directory/device/size, exact deletion manifest, reclaim time,
fresh account allowance and post-PG headroom remain required readbacks.

Only812,544,000reclaimed bytes would bridge the initial gate. A conservative
planning target of18GiB plus setup margin leaves the13GiB post-PG floor after
the existing5GiB acquisition ceiling; it needs6,181,253,120extra bytes against
the observed sample. This does not change the13GiB gate or guarantee fit.
If actual inventory or remaining1170s cannot support it, stop. Full native
ten-service and production recovery remain unqualified. Owned local test output
expires2026-10-12; the original GitHub artifact expires2026-10-06. The committed
safe synthetic summary remains source evidence; it contains no production dump.
