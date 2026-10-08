# Disabled bounded native Supabase qualification candidate

Prepared for integration-owner review; **not activated or run**. The worktree's
vfs-backed Docker store could not hold the actual image, so no full-image retry,
prune, parallel production load or staging stack is proposed on that machine.
The retained [harness](../../../tests/native_same_host_supabase_recovery.py) and
[disabled workflow](../../../.github/workflows/same-host-recovery-synthetic.yml)
use only stdlib, the existing restore/decode helpers and one public immutable
Supabase image. No production credentials, dump, attachment or business data enter CI.

The single proposed job uses a standard `ubuntu-24.04` x64 runner, at most
**25 minutes**, an 18-minute work deadline and a separate **120-second owned
cleanup reserve**. It reuses the parent's explicitly accepted Oct 3 15:33 UTC
**$0 / Stop usage Yes / 1,657.7 minutes** review without asking the owner again.
It allows no retry, run-attempt >1, larger runner, dependency installation or
paid resource. The reuse window expires after 30 hours; it is not a claim of a
fresh billing API read. Parent review and activation are still outstanding.

The public image is
`supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b`.
The amd64 image ID is
`sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d`.
[Registry metadata](public-image-metadata.json) measures **680,776,146 compressed
layer bytes** (about 649 MiB). Exactly one cold pull has a **240-second client
deadline**. Admit only overlay2/overlayfs, **10 GiB root free**, **4 GiB available
memory**, root-bound Docker/state/output/source storage and no existing CostFlow
paths or image ID. Runtime guards preserve **4 GiB disk / 2 GiB memory** and
reject observed root growth above **4 GiB**. This is observed admission, not a
Docker daemon hard disk quota. A timed-out pull may leave layers; no prune runs.
Only ephemeral VM teardown disposes of them, and teardown is not witnessed by
the job. Actual measured headroom can block a standard runner.
[GitHub runner documentation](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).

The runtime stages are serial, with **one active PostgreSQL container**, 1 CPU,
768 MiB memory, no swap, 256 PIDs, network none, no ports, read-only root, no extra
capabilities and no Docker logs. PGDATA is a 256 MiB tmpfs; three other tmpfs are
16 MiB each. It retains the exact original image startup, wrapped in image-local
GNU timeout. Public pinned config defaults are mounted read-only under the
private custom-config tmpfs, preserving the vendor pgsodium/config startup path.
Their [provenance](public-image-defaults-provenance.json) binds compressed layer
digests, uncompressed OCI diff IDs and exact file hashes. Only 20,549 bytes of
tiny public config layers were read for this preparation; no full image was pulled.

The proposed test creates 37 synthetic rows, an ACL, RLS policy, sequence and
extension in a disposable source, removes that source, and then uses real
`pg_dump`, zstd, bounded decode and the retained target restore. A test-only
SIGSTOP after the real aggregate query lets the controller compare version
150008, rows/content hash, owner, ACL, RLS policy, sequence and extensions before
normal cleanup. A second target loses its controller via SIGKILL; the job must
observe intrinsic expiry and invoke the retained exact-owned cleanup route.
Unknown creation identities or failed cleanup cannot pass. Cleanup addresses
only verified IDs, then checks each exact run name, including failed creation.

The private raw dump is bounded to 8 MiB, decoded output to 16 MiB. Only
`receipt.json`, **at most 64 KiB**, is eligible for an artifact, retained **one day**.
No private fixture, container log, image layer, config Env or raw command output
is uploaded. Private synthetic files/image cache remain until VM teardown.
The receipt always denies production backup and ten-container qualification.

The workflow's `false &&` job gate and blank frozen source commit/tree make this
packet inert. After reviewing it, the integration owner can freeze the merged
source, fill those two identities and remove `false &&` on the exact new
`cloud/same-host-recovery-qualify-20261003` branch. Only branch creation and
attempt 1 qualify. Preparation publication does not activate CI. No live host
restore follows automatically even if this synthetic job passes.
