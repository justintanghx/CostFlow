# Fixed signing source defaults

These source-backed defaults replace empty workflow hashes and the invented
`Test` job name. `execution_enabled` and all authorizations remain false. This
record describes existing evidence; it does not install or enable a producer,
CI workflow, or signing entry.

## Integrated default before initial installation

The current disabled policy uses the generic producer and exact real-CI route,
frozen in [FROZEN_INSTALLATION.json](generic-producer/FROZEN_INSTALLATION.json).
Producer code commit `4100ed969bd00b59d5f8d3408226103486334bc4` and tree
`60e482f2a1f25ae4a90b5b8c2a442148706e9dd4` are offline Git objects and installation
data only. No producer ref, workflow registration or cloud execution exists for
this candidate. Its enabled workflow hash is
`8fbd005775f5b9eb54c97e45da5f1ee1f39d8d1c807683abfea7a110ef31504c`;
the checked-in generic workflow remains literally false with hash `99350d39…`.
Future installation must reproduce and read back the exact frozen candidate,
not substitute an enabled descendant or the disabled C preparation commit.

The product SHA stays independent data. New products require the newest successful
attempt-1 CI for that exact SHA: main/master push, or a current open/unmerged
same-owner nonfork `cloud/generic-product/*` PR to main/master. All three required
jobs, run and current PR head must agree; a newer failure cannot fall back to an
older green run. Future producer installation/execution, quota/history/storage,
real CI and Windows artifact readback remain unqualified.

The closed original-artifact exception below remains usable immediately in the
already approved native batch. It does not wait for generic producer installation
or require a rebuild. Existing owner custody/installation/acceptance authorizations
remain in force. The previous downloaded package and its owner Check plan are
historical evidence; the integrated 37-file package requires a new exact Check
before the first immutable v1 installation.

## Reviewed definitions and scope

The original unsigned producer definition is 5,420 UTF-8 bytes with SHA256
`afbd27d27164aa5ad8db72907009301f6cc533f0c17b480eab8787fb944426a7`.
Its only allowed branch is `cloud/unsigned-product-activation-v5`, event `push`,
actor and triggering actor `justintanghx`. Successful first-attempt
[run 37156911118](https://github.com/justintanghx/CostFlow/actions/runs/37156911118)
used workflow HEAD `09d0102fc618858f22056721b1a2ae3ac2055b41` and one
`unsigned_product` Windows job. This is the historical original-package
acceptance basis. Its separately frozen product source is
`550d14fbfb4d90867b66c639fff75237c456020d`; it is not an installed generic
producer whose HEAD equals the product source.
[Exact producer definition](https://github.com/justintanghx/CostFlow/blob/09d0102fc618858f22056721b1a2ae3ac2055b41/.github/workflows/cloud-unsigned-product.yml).

The current main CI definition and the definition used by successful
[run 34635169952](https://github.com/justintanghx/CostFlow/actions/runs/34635169952)
have identical 7,724-byte contents with SHA256
`de16ed9d516ff863c1be60b0d30f860addd24c728428c0c917ab9763d503e2c2`.
The actual required jobs are `windows-checks`, `postgres-linux`, and
`postgres-coverage`; all three completed successfully on attempt 1 for source
`c2f889cb7543e94df600895fc70ebdcd45969f2a`, owner, non-fork, `pull_request`,
branch `codex/bugfix-batch-20260910`.
[Exact CI definition](https://github.com/justintanghx/CostFlow/blob/c2f889cb7543e94df600895fc70ebdcd45969f2a/.github/workflows/ci.yml).

Historical CI defaults allowed main/master and that exact observed branch, with no branch
prefix expansion, `push`/`pull_request`, and owner actors. Existing CI triggers
main/master pushes and pull requests; cloud producer branch pushes do not
automatically run it. No additional CI job or repeat CI run is required for
the original-package acceptance. Its Windows CI job took about 77 minutes in
the historical run; that run is not part of the new signing batch allocation.

## Original package and future producer

Read-only API observations at **2026-10-04 08:28 UTC** confirmed original
artifact `11285802911` was unexpired, 196,646,150 bytes, digest
`sha256:05a78616430b876c7d94528705d18a95a352dce34d5e7d2142845aa9657775d0`,
expiring `2026-10-04T22:06:48Z`.
[Producer artifact metadata](https://api.github.com/repos/justintanghx/CostFlow/actions/runs/37156911118/artifacts).
The exact [source-550 Actions query](https://api.github.com/repos/justintanghx/CostFlow/actions/runs?head_sha=550d14fbfb4d90867b66c639fff75237c456020d&per_page=100)
returned zero runs. A newly approved owner batch can therefore use the
already verified original package through the exact one-package
`legacy-original-acceptance` exception, without rebuilding or claiming
historical source CI. Old runs are not rerun.

At the same observation, current main had no producer workflow file
([contents endpoint](https://api.github.com/repos/justintanghx/CostFlow/contents/.github/workflows/cloud-unsigned-product.yml?ref=main), HTTP 404).
The original v5 workflow, fixed source/version/allocation, and consumed-run
history remain unchanged. Generic operation needs a separately reviewed
producer that keeps its installed control HEAD separate from the requested product
SHA and derives source/version/lock/recipe data, plus the exact existing-CI route. Its frozen
workflow bytes and successful exact-source jobs must then satisfy the source
contract. Filling these historical defaults alone does not establish that
future route.
