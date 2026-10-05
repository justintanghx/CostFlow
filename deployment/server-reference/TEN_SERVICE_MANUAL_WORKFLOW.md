# Independent manual cloud construction workflow

Candidate: `.github/workflows/ten-service-cloud-rehearsal.yml`, controlled by
`scripts/ten_service_cloud_ci.py`, on isolated branch
`prep/cloud-ten-admission-diagnostics-20261005`. This candidate is manual-only; prep
pushes do not activate it. No dispatch, product PR/main update, production
runner, server/TAT call, secret, account grant, trust exception, mirror, paid
resource or production data transfer was performed.

Use the published CPU-fixed source SHA `ff1d62e24aefba6628045578da85ff3fa3c32a06`,
tree `1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`. The construction SHA/tree are
reported with this diagnostic delivery. The published ad1f source is a historical
ancestor and must not be selected: its observer omitted the visible cgroup root.
The updated wrapper requires the shared complete CPU-hierarchy reader before
preparation and refuses that old API. A reviewed source must include this fix.

- Retained executor/runbook: [ten-service entry](TEN_SERVICE_CI_ACCEPTANCE.md).
- Exact PG: `supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b`.
- PG linux/amd64 image ID: `sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d`.

The construction SHA is the remotely verified commit of this candidate,
reported with delivery. It is a separate checkout from the immutable source.
The source must include the retained ten-service API, complete CPU gate and reviewed frozen metadata;
a future product candidate may be selected only after its exact tree review.
No file or recipe is written inside the clean source checkout.

## Native path and bounded admission

One `postgres-linux` job uses `ubuntu-24.04`, fixed x64 hosted Linux, no service
container, matrix or production/self-hosted runner. The workflow has
`contents: read`, no secret inputs and fixed SHA-pinned existing checkout,
Python and upload actions. Both checkouts disable credential persistence.
The job timeout is25minutes. One-attempt guard rejects reruns; dispatches are
serialized by a separate concurrency group with no cancellation of an active
run. Product `ci.yml` is unchanged.

Eight typed manual inputs bind construction/source/tree, the hash/timestamp of
the owner's private account allowance review, existing included minutes/bytes,
and confirmation of zero incremental spend. Require review<=1hour old, >=25
included standard-Linux minutes and >=2MiB existing artifact allowance.
The account's existing no-paid-overage/stop-usage control must be confirmed in
that review. The workflow neither creates such a control nor reads billing via
a new permission. These input claims are owner evidence, not an independent
billing query; missing or unverified allowance blocks dispatch.

The first gate creates only unique private fixture directories on the
ephemeral hosted VM, using its existing noninteractive sudo to create owned
0700 directories under `/srv`. Existing collisions block rather than chown,
chmod or overwrite another directory. This is local fixture preparation and
creates no production/remote access grant. The native interpreter is3.13.7,
with Business's source requirements plus fixed pytest/psutil/packaging support.
No Qt/browser/full product dependency setup, cache, apt install or daemon
configuration is required. The support releases were verified at
[pytest8.4.2](https://pypi.org/project/pytest/8.4.2/),
[psutil7.0.0](https://pypi.org/project/psutil/7.0.0/) and
[packaging25.0](https://pypi.org/project/packaging/25.0/); actual install remains
an authorized future CI action and may fail without relaxing TLS/index rules.

| Phase | Ceiling / gate |
| --- | --- |
| Whole job |25minutes; internal absolute deadline24minutes from first gate |
| Native dependency bootstrap |3minutes; checkout/setup time is also charged to the absolute margin |
| Before any image acquisition | Actual COW driver, root free>=13GiB, effective memory>=4544MiB, verified complete CPU hierarchy>=2000millicores; >=1170s remaining |
| Exact PG once |<=180s command, <=5GiB added peak, continuous8GiB root/1GiB memory reserve |
| After cached PG / before remaining images | Fresh retained observer; root free>=13GiB and full acquisition/cost/source gates |
| Remaining image acquisition/builds |<=210s total, <=5GiB added peak, serial1CPU/1024MiB equal-swap classic builds |
| Before runtime | Fresh actual root free>=9GiB, memory>=4544MiB, verified CPU>=2000millicores, >=690s runtime plus outer cleanup margin |
| Ten-service runtime | Retained600s work +90s cleanup; caps total3264MiB /2CPU |
| Outer cleanup / always recovery | One shared<=90s deadline for core and outer owner; never beyond the24minute absolute cutoff; always step timeout2minutes |
| Public artifact | One explicit summary<=64KiB; own receipt<=48KiB before workflow additions; retention1day |

These maxima are conditional, not a guaranteed fit or reserved host capacity.
The initial13GiB gate alone cannot promise13GiB remains after PG. The second
13GiB gate must pass on actual bytes, otherwise the run stops and cleans owned
resources. Nominal SSD, compressed layer descriptors, image virtual sizes and
historical runner results are not resource admission. Native setup, slow pulls
or package resolution can consume the margin and correctly block runtime.
The controller measures0.5s samples, stops its owned command on a breached
floor, checks COW `overlay2` or the known containerd overlayfs snapshotter, and
does not change the current cloud VFS daemon or delete foreign caches.
CPU readback uses affinity and all leaf/ancestor/root quotas. Docker/host CPU
count is only an additional upper bound. A quota at a namespace-visible root is
read even for `0::/`; hidden ancestors still prevent admission. Unsupported,
missing or unreadable controls fail closed before image acquisition. The same
reader is used by the retained observer before subsequent acquisition/runtime.

Entry observations are saved before rejecting admission. Disk and time use
separate `initial_root_disk_insufficient` / `initial_time_budget_insufficient`
codes. The summary and stdout show measured root bytes, required bytes,
deficit and remaining/required seconds. Memory/CPU fields appear only after
their actual reads; an early disk refusal does not establish those gates.
Stdout contains only sanitized fixed codes and bounded numeric fields, never
exception text, environment, private paths or provider output. Always recovery
preserves the original failure/stage and numeric entry observations even when
it must replace an incomplete cleanup report.

## Observed refusal and existing zero-spend capacity route

The owner's first real manual [run37307320026](https://github.com/justintanghx/CostFlow/actions/runs/37307320026)
used source `ff1d62e24aefba6628045578da85ff3fa3c32a06`, construction
`6e8f65b53411866f60542ac697e3e0ad36a58b96`, and Ubuntu24.04 image
`20260927.320.1`. Artifact11344641124 is888bytes; its ZIP SHA-256 is
`2c427fc072e175c1c401b30214caa2d2e724cbfef31e36aebcfd6710b9da3081`.
The old controller reported `initial_disk_or_time_budget_insufficient` at
preflight. Its cleanup sampled root free13,146,099,712bytes (12.243GiB),
812,544,000bytes below13GiB. Disk independently justifies refusal. The old
receipt did not preserve exact entry bytes/seconds, so these are explicitly
cleanup observations, not invented entry measurements. No image acquisition
was admitted, zero images were removed, runtime was absent, cleanup completed
and native qualification was false. The diagnostic patch does not change a
resource threshold or turn this attempt into qualification.

The existing standard hosted VM has a candidate route to reclaim unused Android SDK files without
creating a runner, disk or paid resource. The actual runner image's
[official installation source](https://github.com/actions/runner-images/blob/ubuntu24/20260927.320/images/ubuntu/scripts/build/install-android-sdk.sh)
places that SDK at `/usr/local/lib/android/sdk`; this rehearsal uses Python,
Docker and Git and does not consume Android tooling. This is a candidate
reclaimable path, not proof of its current allocated size. Before a separately
approved future run, use bounded read-only inventory on that same ephemeral VM:

```sh
timeout 30s readlink -e -- /usr/local/lib/android/sdk
timeout 30s stat -c '%d %F' -- / /usr/local/lib/android/sdk
timeout 30s du -x -B1 -s -- /usr/local/lib/android/sdk
timeout 10s df -B1 --output=size,avail -- /
```

The owner must confirm a real directory on the root filesystem, absence of
symlink/mount escapes, no required rehearsal tool beneath it, and select an
explicit literal file/empty-directory deletion manifest. Inventory-only
`scripts/storage_lifecycle_audit.py` remains inventory-only. A subsequent
reviewed prep patch may delete only those enumerated files and then empty
directories child-first within a bounded setup window. Do not add recursive
root deletion, a glob, Docker prune, a third-party cleanup action, a daemon
change or a new cleanup framework. No SDK deletion or inventory on that VM
was performed by this diagnostic preparation.

Recovering only812,544,000bytes addresses the initial13GiB gate but gives no
post-PG margin. Plan for at least18GiB free after native bootstrap, plus setup
margin:13GiB post-PG floor + the existing5GiB PG acquisition ceiling. Relative
to the observed sample,18GiB needs6,181,253,120additional bytes (5.757GiB).
This is a planning target, not a new admission threshold or guaranteed fit.
Fresh actual13GiB post-PG,8GiB continuous reserve, memory/CPU hierarchy,
time/source/cost gates all remain mandatory. Reclamation consumes the same
24minute deadline; if setup leaves less than1170s, admission still refuses.
Current SDK allocation, literal manifest, reclaim time and post-PG headroom
remain owner readbacks. If they cannot meet the retained gates, stop; the
production Lighthouse host and the current local VFS/hidden-cgroup environment
are not admitted substitutes. No rerun, SDK removal, larger runner or new
resource is automatically requested.

## Actual acquisition, current oracles and failure behavior

Acquire exact PG once; then the four frozen vendor images and two pinned Python
bases from the reviewed metadata, with actual cache ID/platform readback.
Extract BusyBox/musl from a stopped, constrained, labeled copy container using
the exact Auth ID; verify both pinned byte hashes and positively remove the
copy container. No separate helper download/package/replacement is accepted.

Create bounded contexts using tracked git archives only. Reject symlinks and
traversal; keep the ancestor private while preserving readable/executable
tracked source modes for nonroot container processes. Adapt only the base,
ownership label and normal official-PyPI binary-wheel install environment;
shipping code, requirements and payload remain source-backed. Classic builder
flags enforce1CPU/1024MiB/no added swap; builds are quiet, no-cache and serial.
Normal public CA verification remains enabled. Each built image's actual
distribution/version inventory is collected by a bounded network-none helper,
hashed, then attached along with source/tree/archive/recipe labels through a
metadata-only image build. The three application image size cap is512MiB each.
Business/projection/retention share one final image identity.

The controller constructs fresh acquisition/runtime admission and calls the
retained executing entry with the corrected CPU gate, which actually starts ten services, performs current
protocol/SQL/worker/TOTP/TLS/retention oracles, captures unchanged common-window
IDs/StartedAt and verifies strict owned cleanup. It accepts no prebuilt runtime
receipts or production DSNs/configuration. Both native result and outer
cleanup/baseline restoration must pass for the job's terminal success.

Every exception/SIGINT/SIGTERM enters cleanup. Helpers register before an
ambiguous create. The deletion graph includes both actual same-run labeled
images and individually registered newly acquired base/provider IDs. All
visible image parents are read; baseline IDs, foreign tags/digests, foreign
children and container references protect their shared ancestors. Validate
ownership/references again before each removal. Delete explicit IDs children
before parents using `--no-prune` without force, so new foreign references also
block at the daemon. Build-tag collisions block before overwrite. Literal source/context manifests drive
file/dir cleanup. No global kill, prune or recursive deletion exists.
Incomplete daemon pulls are reported unverified even if visible image IDs
are absent; hosted VM teardown is not independently observed or called success.

An always step reads the same-run private journals after controller interruption
and reconstructs only literal owner cleanup through the retained lifecycle.
PID creation time, exact argv/marker, image/label/ID, private root, current
GitHub run and source review are checked before deletion/termination.
Unjournaled partial files or unverifiable state remain failures. Missing journals
cannot certify owner closure. Repeated recovery accepts a positively absent
private directory and preserves prior resource errors; recovery never promotes
an interrupted run to qualification.

A fresh0.5s sampler covers the whole outer cleanup, including old-sampler
shutdown, native/helper release, image deletion, literal files/dirs and final
inventory. Always recovery uses the same sampler/deadline for its core and
outer owners. Keep8GiB root and1GiB effective-memory reserves with<=1GiB added
cleanup peak. Latch faults and continue only bounded release/readback; absence
of objects cannot hide insufficient/unreadable resources, clock disorder or
coverage gaps>2.1s. Any fault reports `cleanup_incomplete`. Commands reserve
four seconds for owned TERM/KILL/reap; no pull/build/create/start is permitted
in cleanup. The90s/absolute deadline remains a gate and a missed deadline fails.

Runtime `status=passed` alone is insufficient: require its qualification flag,
no controller exception/pending interruption, successful resource coverage and
complete cleanup. Preserve diagnostics and restore signal handlers even if
cleanup raises; a late journal failure cannot turn into success.

The always step preserves a small sanitized summary after success/failure,
including source/control SHA, fixed failure stage/code, actual capacity minima,
current oracle counts/totals, two container-ID/image/start/cap snapshots,
proof byte hashes and cleanup verdict. Raw env/config, tokens, cert/key,
build/provider output, SQL rows, git archives, private journals and runtime
receipts are not artifact paths. The final gate runs after artifact preservation.
The2MiB owner storage allowance is a conservative proposal above the64KiB text
cap for upload/provider overhead; it is not a provider storage measurement.
One-day retention is the action's configured minimum.
[Official artifact retention](https://github.com/actions/upload-artifact#retention-period)
describes the action setting.

## Minimum default-branch registration

Only add this exact new file on main/default branch:
`.github/workflows/ten-service-cloud-rehearsal.yml`. Its two immutable checkouts
keep the construction script/tests and source on their separately reviewed
published commits; no existing product workflow or product PR change is needed.
GitHub requires default-branch workflow registration for manual dispatch.
[GitHub manual-workflow documentation](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)
also permits choosing a non-default branch after registration.

Registration is the integration owner's separate action, not performed here.
The later observed manual run above records main head
`916c85b88e7fe1d364d134a846fb624272cb1c58`; registration has therefore occurred
outside this prep. Its historical preparation constraints remain:
The existing product CI listens to main pushes/PRs. Registration must use the
integration owner's explicitly approved route that avoids starting ordinary
product CI; that route is not established by this preparation.
Do not invent a skip or bypass required acceptance. The25minute budget here covers
only this manual job and does not cover unintended product6-job runs.
Keep the already qualified product source SHA and its receipts distinct from
registration-only metadata. Do not silently bypass required product acceptance.

After registration, the owner may fill the eight inputs using the delivered
construction SHA and source SHA/tree above, fresh included allowance evidence
and zero-overage confirmation. This prep performed zero dispatch. The observed
first attempt stopped at preflight; full admission, acquisition/build timing,
native ten-service runtime and actual nonroot PG/Supavisor compatibility remain
unqualified until a separately authorized admitted run succeeds.
