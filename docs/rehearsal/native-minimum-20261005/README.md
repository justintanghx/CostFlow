# Native Windows repair diagnostic — 2026-10-05

The owner dispatched run [37264209681](https://github.com/justintanghx/CostFlow/actions/runs/37264209681)
once on `main` registration commit `aadf87b20354c3908d648c0765de8c90a7372094`.
Its single `windows-2025` job checked out repaired product commit
`8ba3d1c23b7feaae607c9e6ea5e3669d82f039a9`, tree
`e272a22c905a3ec4fa6984374f3f5c0bc5733909`, clean, using Python 3.13.7
and the existing hash-locked dependency setup without a new cache.

Independent original-artifact readback confirms **103 A +2 B =105 passed**, with
zero failures, errors or skips, exact case identities, both successful exits,
source/entry binding, API byte count/digest and ZIP CRC/member checks. The native
diagnostic is qualified; `full_ci=false` and `release_qualified=false` remain.
It does not replace retained full CI, installed desktop/upgrade acceptance,
production-host recovery or signing qualification.

The exact original API artifact `11325672046` is archived as
[`native-minimum-37264209681-reports.zip`](native-minimum-37264209681-reports.zip):
28,736 bytes, SHA-256
`10181866f33a202c0369f70196e11d78c34cc7783909ac208700f419a46daf15`.
Its one inner ZIP contains the two sanitized JUnit reports, two exact manifests
and source-bound summary. GitHub retention was one day, expiring
2026-10-06 04:38:09 UTC. This preparation archive preserves the qualified result
without changing the product prep ref or producing another workflow artifact.

[API binding](api-binding.json) records job `111617479343` from
04:35:49 to04:38:17 UTC: 148 seconds, rounded per executed job to
**3 job-minutes /6 conservative units**. The total authorized stage remains
185 job-minutes /350 units; cumulative spent is95/180 and remaining90/170.
The producer/signing reserve75/150 remains, leaving15/20 unreserved.
See the [independent verification](native-terminal-review.json).

No second dispatch, product PR push, deployment, server/grant/secret mutation,
activation merge or signing was performed by Recovery. Full-CI budget admission
remains a separate owner decision. Historical receipts grant no execution authority.
