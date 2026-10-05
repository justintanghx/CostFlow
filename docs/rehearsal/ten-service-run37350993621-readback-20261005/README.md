# Actual d80 run37350993621: SDK descriptor refusal

Read-only observation of the parent's single manual run:
[run37350993621](https://github.com/justintanghx/CostFlow/actions/runs/37350993621),
job111901489319, construction d80b6f773447a98d17853aad02b76583b7bb653c/tree
4ca785ed19ece6e467ed05b8515afa3485e18f08. Attempt1, actor justintanghx,
workflow375347383 at .github/workflows/ten-service-cloud-rehearsal.yml,
ubuntu24.04. [run-metadata.json](run-metadata.json) contains selected API metadata;
[summary.json](summary.json) is the byte-exact original sanitized artifact.

The job entered17:47:01UTC, before the parent's17:53 deadline, and ended17:48:03.
The run was created17:46:55 and updated terminal-failure17:48:04. Gate, both fixed
checkouts, Python3.13.7 and dependency bootstrap succeeded. Capacity preparation
failed17:47:58; serial acquisition/runtime was skipped. Diagnostic preservation
and one-day summary upload succeeded; terminal acceptance failed.

## One established cause

Fixed stage capacity_preparation, reason **sdk_inventory_descriptor_bound**,
active candidate platforms, error class ValueError, errno null. The unchanged
[canonical inventory](../../../scripts/storage_lifecycle_audit.py#L65) eagerly opens
each encountered child directory and appends its FD to pending; its line99
guard refuses a new directory while len(pending)>=256. This is a program guard,
not an observed kernel EMFILE, permission or budget-expiry failure. It is
directory topology rather than the direct SDK child-count limit. The separate
30,000-entry limit applies per inventoried direct child; platforms did not finish,
so its exact entry count and allocation remain unknown.

Original summary recorded11 direct SDK children and a complete short snapshot:
.knownPackages, .temp, build-tools, cmake, cmdline-tools, extras, licenses, ndk,
packages-list.txt, platform-tools, platforms. The first10 were verified;
58,008 entries and8,959,438,848B allocated were counted in that prefix. platforms
has observed root identity only. No inference is made about the prior run's
unrecorded unknown-child name.

| Measured admission field | Bytes/value |
|---|---:|
| Root free before |13,143,113,728B|
| Preparation target |21,541,945,344B|
| Deficit |8,398,831,616B|
| Root final |13,143,126,016B|
| Final-minus-before |+12,288B; no SDK reclamation credit|
| Host memory upper bound |7,258,775,552B|
| Required memory |4,764,729,344B|
| Host CPU upper bound |2,000millicores|
| SDK controller hard address space |268,435,456B|

Selected=[], removed0, pending0, preflight_complete=false, root_preserved=true.
Read-only Docker info returned0, stdout9763B/stderr0, JSON verified. Existing /mnt
shares the root device and was not used for admission. Effective memory/CPU
hierarchy admission remained deferred. The summary's seconds_remaining59 is
the SDK preparation window, while seconds_required1170 refers to the later
whole-chain reserve; these fields cannot be compared as a time refusal.
The streaming repair separates those clocks without changing either deadline.

## Qualification and evidence

Cleanup complete covers **no image or container mutation admitted**. It does not
qualify ten-service cleanup. No PG/vendor acquisition, container startup,
SQL/business/TLS/restore oracle or full-stack cleanup was run. Both native
ten-service and production-recovery qualification are false; production_calls0.
This observer dispatched/retried/cancelled nothing and invoked no server.

Artifact11362526944, ZIP2429B, SHA256
c5d3dcbc5fe7593cc181e6b0bde57462859b04a3d6c6e87cd7e6b820da149822.
The ZIP contains only summary.json,9416B, SHA256
1d2dbdc8ba8ebc3c5d761eb97e4bd8ff314be18fe79559c9341401dbb646a0a4.
Expires2026-10-06T17:47:58Z; no raw job log or signed download URL is published.
[public-terminal-diagnostics.txt](public-terminal-diagnostics.txt) retains only
the three fixed terminal diagnostic lines and numeric values.

Submitted eight inputs were confirmed by the parent against packet commit
e401b727cf0d38a30fe25b03c6c63eb825735884: official evidence hash
dea2e6b55ae0910a78d9b4f8094e704e3ab12ced5126a74e4b2eb5c00274babf,
17:18UTC/378minutes/2MiB/true, frozen source
ff1d62e24aefba6628045578da85ff3fa3c32a06/tree
1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a. API job metadata and the public
summary do not independently expose/prove the private budget evidence or all
input values. Provider billing/unposted usage remains the parent's ledger work.

Parent authorized the [streaming SDK repair](../ten-service-sdk-streaming-20261005/README.md)
after this failure. It is prepared offline and not dispatched.
[validation.json](validation.json) seals the readback and exact artifact hashes.
