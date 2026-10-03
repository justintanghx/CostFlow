# Inactive fresh-cluster hosted-VM qualification proposal

## Authorized corrective result — 2026-10-03

The parent explicitly approved one corrective transition from failed activation
`3b3723a1`, with `created=false` and that exact predecessor guard. Reviewed
activation `47c9943d396c91c2401e2f94dc795fece76d5193`, tree
`4b382e2bc2bfe7cbe440b655fc1c03c240f06cf5`, was first published directly to the
same dedicated ref, with parents `3b3723a1` and reviewed repair `f83fe16b`.
Runtime source was exactly `f83fe16b06dafd404153ea9c78b920ebcfda9ead`, tree
`940a1e886a710d9e80c9a3f7feda826a7ba3f62e`. No bounds or resource guards changed.
The original parent account snapshot remained `2026-10-03T00:10:59Z`; only the
short failed setup had run since, and conservative1500-minute/2MiB allowances
were reused as explicitly authorized without inventing a new billing observation.

[Run37082582776, attempt1](https://github.com/justintanghx/CostFlow/actions/runs/37082582776)
**passed in132seconds**. All15 provider/shipping session checks, all17 fresh
proofs, TLS1.2/1.3 and positive runtime/image cleanup passed. The7976-byte artifact
contains only the four allowed original JSON receipts,27044 uncompressed bytes,
retained for one day. [Archive and hash index](../qualification/archive/2026-10-03-fresh-cluster-qualified/README.md)
preserve those exact bytes and distinct source/run identities; local read-only
receipt validation also passed. Production restore, full-stack and release flags
remain false. The original first failure below stays failed. This ordinary
workflow remains disabled; no further automatic retry is authorized.

## Actual first activation and focused repair

The parent separately authorized one activation after reviewing fresh
GitHubFree/account-wide $0 Stop usage at `2026-10-03T00:10:59Z`, with conservative
1500-minute/2MiB allowances. Activation `3b3723a1`, tree `fb607d29`, first published
directly to the designated previously absent ref, produced
[run37081212239](https://github.com/justintanghx/CostFlow/actions/runs/37081212239),
attempt1. It **failed during setup**, before resource preflight, image acquisition
or any restore/container execution: locked installation and pip check passed,
then doctor rejected the workflow's unsupported `--venv` argument with exit2.
Receipt validation found no runtime receipt and no artifact was uploaded.
The ordinary focused repair removes that argument while retaining setup's
required `--venv`; the real doctor invocation and68 focused contracts passed.
The [failed-run archive](../qualification/archive/2026-10-03-fresh-cluster-setup-failure/README.md)
preserves the original failure metadata, exact selected error lines and distinct
local repair JUnit. At that first repair checkpoint, no actual fresh-cluster result
or new qualification existed; the separately approved corrective result above
was obtained afterward.

The sections below describe the original reviewed proposal, first failure and
its preparation checks; future-tense activation statements are historical. The consumed activation remains unchanged. This ordinary repair remains
disabled with empty pins; future execution requires a new reviewed activation
identity/ref, matching guard/control pins, fresh budget review and separate retry
authority. It does not reuse the first attempt's authority or relax resource guards.

The development integration is frozen at `d9098f39bfea8bb916124c33cff1c2b5cf06080a`,
tree `6568c90afd373315abcfa48ede656534a3696234`, on both
`cloud/night-rehearsal-integration-20261002` and
`cloud/cloud-chain-integration-20261002`. Its normal merge preserves fresh source
`c673737c` and Windows candidate `bf40407d`, all135 archive bindings and both
status sections; all nine recorded activation commits remain excluded.
The combined source passed1197 focused tests and Ruff. Windows historical
CMS/DPAPI passes remain narrower than OS trust or Setup/UI acceptance.

Fresh source `c673737c` remains runtime unqualified. Its parent-reported saved
executor preflight rejected `fresh_cluster:hidden_memory_ancestors` before any
container creation or restore attempt. No resource guard, namespace or host
security setting is changed by this proposal.

## Proposed eligible executor and inputs

GitHub documents standard `ubuntu-24.04` as a fresh x64 VM; public repositories
have4 CPUs/16GB RAM and private repositories2 CPUs/8GB RAM. These advertised
resources do not establish effective memory headroom or a complete cgroup view:
the retained initial-cgroup-v2/ancestor guard must pass on the actual runner.
Do not substitute `ubuntu-slim`, a container, larger paid runner or changed
namespace ([official runner reference](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)).

The new workflow and `scripts/fresh_cluster_ci.py` prepare one cold acquisition
profile around the unchanged qualified rehearsal. Required inputs are the
frozen Git commit/tree, existing hash locks, the Git-archived compatibility
receipt, and only these qualified official image references:

| Service | Exact official reference | Qualified amd64 image ID |
| --- | --- | --- |
| PostgreSQL15.8 | `registry-1.docker.io/library/postgres@sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb` | `sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d` |
| GoTrue2.189.0 | `supabase/gotrue@sha256:385184459f57569c54c25209f51f3b2be99ddd7c4ce9e3555b5d3eea8447b7cf` | `sha256:369913f15697d0b2f41fd556ce39f6f979512649f40c2e2e1abf4ed03b5591e7` |
| PostgREST14.12 | `postgrest/postgrest@sha256:54000f24847d01a2c2302e0041cf0618b875c57fb48507d743cfa9aaa50bf43c` | `sha256:f4cf0696ca63f31ea41adfe8f49fd2977ea8708a6153c218180713d64669586d` |
| Kong3.9.1 | `kong/kong@sha256:6addf50e6bd8d578314cb9ce4f2d2d1e3781d2edecef59f707e00c6e05d384f5` | `sha256:d2ccf3dc8b789c7afd999c1290e119a19a3ade5512586a6b1a83b2f0c4c6e62a` |

The unchanged archived manifest template SHA256 is
`deff1a74106498c6129deb2f8ddbcbdc2c6f2b80cf2e6b147081f044ef4bc179`.
Its derived runtime manifest binds the published proposal source and normalizes
compatibility evidence to the canonical Git path
`docs/rehearsal/container-auth-20261002/compatibility-result.json`, SHA256
`0ec01eaad7b582ca9aa31846af0c4ec513c2e9567513ef1ce8864c60107a9f38`.
That historical receipt's source, run ID, image IDs and positive cleanup are
verified without reading its old executor paths. The original archived bytes
are preserved. No saved-executor image, hidden task state or binary cache is
an acquisition input.

## Bounds and acceptance

The workflow is literal false with empty source/manifest/budget pins. There is
no dispatch or retry path. A later parent-reviewed activation would require a
single newly created `cloud/synthetic-fresh-cluster-qualify-20261002` ref, attempt1,
fresh GitHubFree included headroom of at least60 minutes/2MiB and the existing
account-wide $0 Actions Stop usage control. The budget snapshot must be no older
than one hour. Pin approval and live account verification remain parent actions;
the receipt records that attestation, not a new billing API observation.

One Ubuntu job has a30-minute ceiling and a26-minute absolute work/cleanup
deadline, with4 minutes reserved for runner/upload overhead. Hash-locked setup
is capped at8 minutes; acquisition/runtime at17 minutes. Every pull is quiet,
normal, digest-pinned, amd64 and limited to120 seconds, with no login, mirror or
rate-limit bypass. Any429 or other acquisition failure stops immediately without
retry ([Docker Hub limits](https://docs.docker.com/docker-hub/usage/pulls/)).
Private logs are capped at64KiB and discarded; only fixed classifications enter
the receipt. Docker uses the same explicit local Unix socket as the rehearsal
and a task-private empty client configuration.

Headroom is read before any pull or container mutation. All four exact image
references and IDs must initially be absent, then each planned removal target
is journalled before its one pull. Local digest/OS/architecture/declared-volume
and image-ID readbacks must match the qualified profiles. A whole-wrapper alarm
covers acquisition and shared source/image preflight. Acquisition/image-cleanup
command timeouts are clamped to the remaining absolute budget; retained image
inspect preflights keep their default command limits under the whole-wrapper
alarm. Earlier caller alarms shorten work
and are restored with elapsed time deducted. Pull/runtime transitions require
450 seconds for the retained300-second fresh runtime, up to120 seconds of image
cleanup and margin. The wrapper alarm leaves150 seconds for final image cleanup.
Its own entry deadline is the earlier of the supplied absolute deadline, any
caller alarm and15 minutes from wrapper entry, keeping work and cleanup inside
the17-minute workflow step with2 minutes for step overhead.

The unchanged fresh path requires distinct source/target PG system identifiers,
typed synthetic globals, empty target, three-way private dump integrity,
complete logical/data/security equality, all15 real provider and shipping API
session checks, all17 fresh proofs, TLS1.2/1.3 and retained negative assertions.
Its300-second bound retains the120-second service cleanup reserve. Required
positive cleanup covers source4 and target6 tracked PIDs, eight containers, two
networks, eight loopback listeners and all private files/directories. The two
target binary-transfer children are included in its six tracked PIDs.

The wrapper then removes only the four journalled, identity-matched image
references and proves both reference and image-ID absence. It never removes a
preexisting image, changes a different identity or runs a broad prune. A failed
or interrupted daemon pull can leave unenumerable partial layers: its cleanup
remains explicitly uncertain and acceptance stays false. Ephemeral VM teardown
disposes that daemon storage; this is a disposal policy, not observed cleanup.
Cancellation defers final cleanup and receipt persistence before delivering
pending signals, preserving false acceptance and positive evidence where known.

Only four named JSON paths are eligible for upload: the CI receipt, derived
manifest, retained runtime result and owned-resource journal. Together they must
be at most2MiB minus64KiB. Validation checks frozen source, manifest, all four
acquisition identities, the exact15 protocol names, all17 fresh proofs, both
TLS versions, every positive owned-cleanup field and scope flags before upload.
Accepted success requires all four files, with unique source/target run IDs,
network/container IDs and names, PID/create-time and listener identities bound
between the resource plan, ownership journal and positive cleanup records.
Failed/blocked CI receipts retain false overall acceptance. Artifact retention
is one day. No dump, key, binary, cache or raw vendor log is uploaded.

No CI, image pull, container, Windows retry, paid resource, system installation,
public port, global trust change, production or release action is activated.
Default container/native/same-cluster profiles, PG lifecycle source and all
release/full-stack gates remain unchanged. A passing future run would qualify
this bounded synthetic cold-image fresh-cluster path only; actual production
backup provenance, full server restoration, formal BUSINESS/rollback, deployment
TLS and Windows acceptance would remain open.

## Source validation

The final proposal source passed1247 focused tests in25.73seconds, including50
new acquisition/receipt contracts and the retained native, container, restore,
migration, Windows and TLS fixtures. There were no errors, failures or skips;
the two existing JUnit record-property warnings remain visible. Ruff and syntax
checks passed. Real task-private POSIX child fixtures proved timeout/cancellation
reaping, output bounds and final cancellation evidence persistence; Docker,
database and provider calls in the new contracts use doubles. All135 archive
bindings and qualified runtime/PG source are preserved. This is offline source
validation, not a fresh-cluster/provider or Windows execution. No `costflow/`
product code changed; generated product docs and the full product/release gate
are not renewed by this preparation.
