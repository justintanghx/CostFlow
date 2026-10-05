# Observed SDK plan-bound refusal

Owner-approved [run37324072993](https://github.com/justintanghx/CostFlow/actions/runs/37324072993)
is completed/failure, attempt1, construction
`3b54cb7e5ee3c17c2b5536aaf18382454f83d1d6`, tree
`b3d9c54a5ff2681c4b95000e2f4dce594945e9b8`; source remains
`ff1d62e24aefba6628045578da85ff3fa3c32a06`, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`.
Job111810210836 ran14:21:46–14:22:06UTC. Actual hosted/fresh-budget gate
passed14:21:49UTC, before the supplied13:26:19 review became one hour old.
The SDK capacity step ran14:21:55–14:22:02UTC and failed at
`capacity_preparation / sdk_plan_bound`. Python3.13.7 setup, dependency install
and serial-image/ten-service execution were skipped. Diagnostics/artifact
preservation succeeded, then the explicit terminal-success gate failed.

[Original summary](observed-run-summary.json) is preserved byte-for-byte;
[sanitized API readback](run-readback.json) includes every step outcome.
Artifact11351715131 is1108bytes, ZIP SHA-256
`f747214a6c843b7f8f24d23cfca77995c9d2095c10493efb480c83737449df6e`.
Its only member is2345byte `summary.json`, SHA-256
`b8b9bf166d2ba041a4b236a8a807b1a6228bb583fc9a6fc542565018dadbfc37`.
No SDK deletion manifest exists in the artifact.

## Actual resource and SDK readback

- Docker info: exit0, stdout9762bytes, stderr0, JSON object verified. It ran
  with inherited unlimited soft/hard address-space limits; the SDK controller
  subsequently records268435456bytes. The previous Go CLI blocker was passed
  in this actual run. Actual CLI/interpreter versions were not recorded.
- Entry root free14,267,363,328bytes; retained13GiB requirement13,958,643,712;
  deficit0. The record's entry remaining time is56seconds. This does not meet
  the larger18.5GiB reclamation planning target by itself.
- Final root free14,267,367,424bytes. `/mnt` is the same root device and was
  explicitly not used for admission. Host-memory upper bound7,397,441,536bytes;
  complete effective-memory/CPU admission is still deferred to the retained
  gate and was not executed.

| Literal NDK revision | Allocated bytes | Inventory entries | Owner UID |
| --- | ---: | ---: | ---: |
|27.3.13750724|2,076,151,808|9,278|0|
|28.2.13676358|2,315,948,032|8,997|0|
|29.0.14206865|2,519,814,144|10,306|0|

All three candidates were selected:6,911,913,984allocated bytes and28,581entries.
Selector need is5,663,969,280bytes, computed from19,864,223,744planning target
minus14,267,363,328entry bytes plus67,108,864metadata allowance. Allocation
is an actual read-only inventory result; no deletion/free-space readback can
be inferred from it. Package revision, ownership, hardlink, ancestor and
inventory gates were reached; actual deletion permissions remain untested.

The actual failed check is the existing combined condition in
`scripts/ten_service_cloud_ci.py`: private serialized plan<=24MiB **and**
compressed worst complete proof<=512KiB−4096bytes. `sdk_plan_bound` is raised
before writing the private plan or pending journal and before any deletion.
The summary records neither size; filenames/full rows were never published.
It is therefore impossible to recover which subcondition failed or either
actual size from this artifact. Do not relabel this as disk, ownership,
permission, deadline, or confirmed compressed-proof overflow.

Confirmed SDK deletion is0; no image/container mutation was admitted.
Cleanup complete has exactly that scope. There is no ten-service common
runtime window, SQL/worker/retention/TOTP/TLS result or production readback.
Native ten-service and production-recovery qualification remain false.

The minimal further diagnostic requirement is to record both serialized sizes
and their limits before the check and split the two fixed refusal codes.
Any supported proof representation repair must retain exact literal filenames,
original ancestor/leaf identities, ordered pending/removed events and the
existing evidence allowance. This receipt does not authorize a new run,
larger artifact allowance, destructive action or new framework.

This follow-up is evidence-only on independent prep branch
`prep/cloud-ten-plan-bound-readback-20261005`; no controller/workflow/test/runtime
change or rerun. The already-published3b54 candidate's226passed focused tests
remain historical offline evidence, not this run's qualification. Readback
verification checks archive/summary hashes, exact member list, arithmetic and
all step outcomes. No dispatch/retry, Docker/SDK mutation, production access,
main/integration change, grant/key/storage/paid resource or full test rerun.
Saved e7a82530/Python3.13.7 remain preserved. Local downloaded synthetic
artifact expires2026-10-12; server action remains unqualified and unauthorized.
