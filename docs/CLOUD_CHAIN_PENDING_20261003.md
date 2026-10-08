# Cloud-chain preparation: current pending acceptance

<a id="current-terminal"></a>

## Current terminal — 2026-10-06

This is the single current engineering status, reached from `AGENTS.md` and
`CLOUD_DEVELOPMENT_HANDOFF.md`. It supersedes the historical preparation statements below
without rewriting their receipts or extending their qualification. The accepted docs-only
record was published at `e67f70cd907ff196f2774ce4b0c54312ff5452ff`; it started at
remotely verified published commit
[`cce9086002a7929efcccc8731169b9f233474deb`](https://github.com/justintanghx/CostFlow/commit/cce9086002a7929efcccc8731169b9f233474deb),
tree `8a95dfa2bc9cba67159ae0a3bef2c7682c823bc6`.
That historical documentation update contained no prep-tree merge or runtime/workflow
change. The later unqualified source integration is recorded below with its own exact
inputs and local evidence. This document is engineering state, not an execution
authorization or a new native qualification run.

GitHub links are stable non-secret references, readable with the relevant repository access.
Recovery directly reread CostFlow refs, CI, producer and the ten-service run and verified the
existing small ten-service ZIP/hash/CRC/sanitized summary. Signing installation/native results
are parent-forwarded owner evidence; this Recovery connection returned 404 for Signing
artifact reads. Do not promote forwarded evidence into an independent Recovery API read.
No token, raw API body or owner-machine path is copied into this update.

| Stage | Accepted exact source and terminal | Qualification boundary |
| --- | --- | --- |
| Product CI | [Draft PR #3](https://github.com/justintanghx/CostFlow/pull/3) remains open/draft/unmerged. Head [`be96ac2128ad6cb3553d969e201a1de88d501ae5`](https://github.com/justintanghx/CostFlow/commit/be96ac2128ad6cb3553d969e201a1de88d501ae5), tree `c4ad329de3aba79d2972c484eba53dbb10407a09`; its two parents are `256cf5ae560d82330e14523f52f823150098bda6` and preserved main `916c85b88e7fe1d364d134a846fb624272cb1c58`. [Run37327558356 attempt1](https://github.com/justintanghx/CostFlow/actions/runs/37327558356) passed all six jobs: windows-a/b/c, postgres-server/publication/coverage. Original JUnit: 11,861 entries, zero failures/errors, four retained optional skips; 11,633 parent nodes allocated once and 228 subtests passed. Workflow SHA256 `c32cbfbd5249841e9cf5745206c64e8e8ce2f978f08dd7c7f1e76937de678791`. | Exact retained product CI passed. Five report artifacts total 13,903,173 B, one-day retention, observed conservative upper 202 units against the approved 270-unit/55-MiB cap. No repeat full CI follows from documentation or this controller candidate. |
| Generic unsigned producer | Installed control [`0167dc04b19888b0b87dcc691ab897d2ab33670c`](https://github.com/justintanghx/CostFlow/commit/0167dc04b19888b0b87dcc691ab897d2ab33670c), tree `bc8064437f4d1bea345507f8c105fcf005ecdbd3`. [Run37404489708 attempt1](https://github.com/justintanghx/CostFlow/actions/runs/37404489708), job112078891448, passed authentication, real unsigned build/self-test, one pack, all original transport/artifact readbacks and six-field handoff; 512 Windows seconds, individually ceil9 minutes/18 units. Product source is the accepted PR head; application/lock/recipe bytes remain bound to frozen `550d14fbfb4d90867b66c639fff75237c456020d`, tree `836b8ae9d03b987b198cbaef4976bde835dd3bcf`, `2.4.7-rc.1`. | This is unsigned app payload and its signing-input sidecar. The ZIP has no Setup/FullSetup/Update.exe/nupkg/RELEASES installer assets. Build/pack acceptance does not qualify installation or update behavior. Earlier producer failures remain failed, consumed attempts. |
| Ten-service cloud closed loop | Construction [`b636370569fe572a29279fad7b61880199124396`](https://github.com/justintanghx/CostFlow/commit/b636370569fe572a29279fad7b61880199124396), tree `9e1ba090e75415b5fbeaf240bde940a1cb189b2f`; actual runtime source [`53044c1bd3c1dcb22df6f367e06d5e6de28e6fe2`](https://github.com/justintanghx/CostFlow/commit/53044c1bd3c1dcb22df6f367e06d5e6de28e6fe2), tree `30918ba1fef008d296b4b1c761b3034cabc52230`. [Run37412719979 attempt1](https://github.com/justintanghx/CostFlow/actions/runs/37412719979), job112104521163, passed in336 Linux seconds. The sanitized summary says `native_ten_service_qualified=true`, runtime passed, all ten services running together in both snapshots, auth/session/TLS/Admin/SQL/projection/worker/retention oracles and owned runtime/image/SDK cleanup passed. Runtime receipt SHA256 `d42508a7a758d72a2e27db2561fe1cbe814e4954bfecf3fb225d12d928124774`. | Bounded hosted synthetic closed loop only. `production_calls=0` and `production_recovery_qualified=false`; ephemeral VM teardown is not observed. It does not prove a production backup, fresh physical server restore, deployment capacity or production image/config acceptance. |
| Real internal Signing and replay | Owner-installed tag [`costflow-signing-fixed-v6`](https://github.com/justintanghx/CostFlow-Signing/tree/costflow-signing-fixed-v6), commit `babb3fda020b33530317882a6459a8e2d353383e`, tree `febc197622ed6ebc71ded4122606f5014a9e78fb`. [First run37449626136](https://github.com/justintanghx/CostFlow-Signing/actions/runs/37449626136), job112222762698, attempt1, succeeded in252 seconds; every signed byte, 13 receipts, Root and owned-key positive cleanup passed. The payload has3,106 files/421,705,442 B with one signing target; 13 counts receipts, not payload files. [Replay run37451304545](https://github.com/justintanghx/CostFlow-Signing/actions/runs/37451304545), job112228269761, attempt1, produced the accepted expected `failure`/`FIXED_ARTIFACT_REPLAY` in109 seconds, before PFX exposure/native signing/Root mutation. Full diagnostic bytes passed. Acceptance completed `2026-10-06T10:42:13.797913Z`, before replay deadline `10:45:09.524893Z`. | Scoped internal native signing plus replay accepted; this is application payload, not an installer. Public release/promotion, consumer trust/SmartScreen and Windows install/upgrade remain false. The first controller invocation initially failed strict title identity; later same-run strict checks passed. Do not claim the initial unattended invocation was error-free. No third/reissued dispatch, clock reset or deadline extension occurred. |

### Immutable artifact references and expiry

The following CostFlow artifact identities/digests/expiry timestamps were read directly
for this update. Keep the accepted original bytes through the already approved custody
route before expiry; this document performs no transfer, retention extension or rebuild.
An expired artifact or an unreadable original blocks dependent work; it does not authorize
regeneration. Git/source identities and receipt hashes do not recreate expired binary bytes.

| Run / artifact ID | Original artifact | Bytes | SHA256 | Expires at UTC |
| --- | --- | ---: | --- | --- |
| 37327558356 / 11353836667 | costflow-windows-a | 7,664,232 | `c97b563aa390a4a1278521fb1f6a864a9184fc7fdbff8e0efee138a5bb972522` | 2026-10-06T15:05:37Z |
| 37327558356 / 11354721464 | costflow-windows-b | 1,715,135 | `6d60adb5e1e5911010aec397bbbf5e3b2fc52b094f0efd9b304d919d7d336dcb` | 2026-10-06T15:18:34Z |
| 37327558356 / 11354561174 | costflow-windows-c | 646,917 | `1a6c926c0e183c32a0196a8ecea4b09839d7f754ba3352f2746b07c6dce14210` | 2026-10-06T15:15:12Z |
| 37327558356 / 11353169871 | costflow-linux-server | 3,604,655 | `37252775ea122059bfe25f128ceb30f755b71b8fc0eefd52cac5b63d5d763e20` | 2026-10-06T15:10:35Z |
| 37327558356 / 11354031557 | costflow-linux-publication | 272,234 | `2216b55da7b6a604a93913f21b52ac4c3749facfca5dccd593ec6e2c28123401` | 2026-10-06T15:05:45Z |
| 37404489708 / 11387335504 | costflow-unsigned-product | 196,683,936 | `146a8e106a9dd4e3b456fba0fc918ca88ea6cdb0bc8b1aa1afae3943fd754489` | 2026-10-07T02:38:36Z |
| 37404489708 / 11387235747 | costflow-unsigned-signing-inputs | 448,573 | `7bad1444e7bd4e9309606a7ad25222bd4ed670d125ceb0fbbdbc1ec9d9fbd729` | 2026-10-07T02:38:58Z |
| 37412719979 / 11389733758 | ten-service-cloud-summary-37412719979 | 5,279 | `ecc4efffbeac41c8150df8e29145067ea3093a74ee03a8979e97e424250dc2b1` | 2026-10-07T04:19:51Z |

The owner subsequently forwarded the first signed artifact's exact original binding:
run37449626136, attempt1, **artifact11406935685**, 186,898,300 B,
SHA256 `266ece23a8bb80125691c0f407f64b3d6d0e2e997cea1c1a378aedee0b3d1c32`,
created `2026-10-06T10:29:01Z`, expires **2026-10-07T10:28:57Z**.
Its application payload has3,106 files totaling421,705,442 B; the sole signed target is
`CostFlow.exe`, 30,113,304 B, SHA256
`7ff5f9db4a627d733cc8497e6bcdd752be4df6b8bde78ab676d1f444e1c6ed28`.
It is not an installer; the 13 accepted receipts are separate from the payload file count.
Original binding record SHA256 is
`59128844693cc764d4daa3945034f4b74b61e6b39d0135ce089942a2a42082c8`.
This remains parent-forwarded owner metadata, not an independent Recovery Signing API read.

The owner also forwarded replay's independent saved artifact binding: run37451304545,
attempt1, **artifact11407042972**, 1,863 B,
SHA256 `e65807870172a762bb01d933bfee83db463bf783516b29c79c50db718a9edf98`,
expires **2026-10-07T10:41:56Z**. Both artifact metadata entries were extracted from the
saved final usage evidence; the owner confirms that each API digest matches the downloaded
bytes' SHA256. No new Signing metadata request or TTL change was made to obtain these
entries. This remains owner-forwarded saved evidence, not an independent Recovery API read.
The two artifacts total186,900,163 B, with retention86,396/86,399 seconds (each at most one
day); all original signed and diagnostic bytes were verified under the existing acceptance.

The installed Signing workflow SHA256 is
`9e4ff9977b64a78fafc034b0426e1891e1760d9312b4dd50f6edfd4fa7425439`;
enabled policy raw SHA256 is `636dd28eb1e39331547e02ec84cb57bd75b1f534c5d83480ca3705ab73bfef7f`
(2,251 B); controlled37 closure SHA256 is
`c71fc685d733c8b4c3d10bd229f60fe1e47d23a6d311b46c1339d30764a7477d`.
Owner final acceptance record SHA256 is
`c5d3b2e2fbbdb2db0ab97a33d70880a391f2368f6ff08e3f57a156c01e9b89a7`;
owner final usage/inventory/binding record SHA256 is
`8a008a52f6b3669fdf14fb71c7177f9d8a2d01bfdf6728255bd61072a8b8b95e`.
Original owner record bytes were not independently loaded here. The batch
`83f73b95669c2d29e887415e91d9f6351dc7a21e715b96d62709df1769477016`
is consumed. All admitted 24-minute first/5-minute replay/29-minute total clocks
include download/verification and are historical, not reusable deadlines.

### Permission and controller preparation

The owner approved and read back one exact **Pull requests: read-only** addition on
the existing source read credential for `justintanghx/CostFlow`, preserving the existing
Actions/Contents read scope. No credential value is recorded; no credential regeneration
or Secret change is implied. Earlier metadata run37437274915 failed Source PR GET with403.
The later metadata-only [run37439842227](https://github.com/justintanghx/CostFlow-Signing/actions/runs/37439842227),
attempt1/job112190621732, on `costflow-metadata-probe-v2` commit
`98e7062655ff8834f7c438b4e92b7e67af489ff7`, tree
`e1410c4a05c2d9a0a033efb58d6522475a945b99`, passed all16 GETs including Source PR GET200.
Its 3,156-byte report artifact11400014819 has SHA256
`e0ef94cc8bd2161916fc8acf16f01e79d6562cc68674415741e1018e68c9bf7d` and one-day retention;
absolute expiry was not forwarded. This is owner-forwarded metadata acceptance, not a new
grant or real signing claim for that probe. Do not reuse its consumed attempt.

The [Signing handoff](CLOUD_SIGNING_HANDOFF.md#current-continuation--october-6) records
the reviewed queued-title companion hash, exact wait contract and 90 passing offline tests
plus the independent 39-case rerun. It remains an uninstalled candidate outside this
docs-only change and the frozen37 installation closure. Only first run37449626136 has
captured initial static title bytes (canonical JSON string67 B,
SHA256 `4a8ac2c69acbce8f26d82ff30cef4aa6030801c741d413a74139e286b16f37b1`)
then strict expected title (116 B,
SHA256 `9a40e3f1d02c0f08523263c57d33dcfc5199f89cb28cac5db3277ea9d18efbf6`).
The initial response was received at `2026-10-06T10:24:57.793662Z`; the later GET
started at `10:27:02.984547Z` and strict pass was recorded at `10:27:03.831479Z`.
The later response's receive time was not recorded separately.
Replay's initial failure category was retained but its title bytes/hash were not;
no identical replay-title observation is claimed.

### Fresh Recovery Signing control — read access blocked

The parent forwarded one read-only check from fresh Recovery task
`01a11110-6489-7505-98ea-53992cc4e0c7`. Name-only checks found
`COSTFLOW_FIXED_SIGNING_ACTIONS_TOKEN`, `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY`
present; no values were printed. The earlier missing key establishes only the old
task's state, not that the environment-owned secret was unsaved or lost.

The completed read-only check used the normal existing proxy, the original
placeholder unchanged in the Bearer header, redirects disabled and explicit
GitHub API version `2026-03-10`. Both workflow GETs returned HTTP 404:

| Workflow selector | GitHub request ID | Safe classification |
| --- | --- | --- |
| `cloud-signing-fixed.yml` | `E34D:2DF9FF:6013104:5FCC2E9:6AC4EEC0` | `resource_missing_or_not_visible` |
| Numeric workflow ID `374600393` | `C49C:28F8AA:601905D:5FC81C4:6AC4EEC1` | `resource_missing_or_not_visible` |

The target was `https://api.github.com/repos/justintanghx/CostFlow-Signing/actions/workflows/`
with the respective selector above. HTTP checks have stopped. The earlier
one-GET report was interim; this is the forwarded final two-selector result.
Actual Signing read access has not passed. A missing resource,
repository visibility and credential binding remain unresolved alternatives;
this response does not establish an invalid token or a diagnosed root cause.
There was no credential, identity or HTTP-route substitution. Read-only UI metadata
for existing Control token `20576372` confirms only Signing **Actions: read/write**
and **Metadata: read**, with no expiration. Its association with the environment's
network-secret value cannot be confirmed. Do not diagnose a token, permission or
API-version error from these observations; do not change a token or try another route.

The latest bounded identity/visibility check used the **same Recovery Network
Secret**. GET `/user` returned HTTP 200, owner `justintanghx` and owner ID
`278867284` matched, GitHub request ID `F271:249CD:793C715:78C33A3:6AC50DBB`.
GET metadata for the target private repository returned HTTP 404, request ID
`A374:4E9FF:7963004:78E605F:6AC50E6E`. Identity authentication passed for the
observed request, while the target repository is not visible through that
credential path. This does not identify a particular PAT, prove which saved
secret value is associated, or diagnose a failure of proxy substitution.
The earlier Control UI metadata remains valid evidence about that listed token
only; its association with the environment value remains unproven. HTTP checks
are stopped; this documentation task repeats none of them.

The dot cloud browser lost its login state. A safe user handoff was sent at
`2026-10-06T15:09Z`; completion has not been received. Keep login protection
enabled and credentials outside chat. Existing ordinary authorization is
sufficient; the outstanding authenticated session, credential association and
usable interface are operational blockers, not missing ordinary user approval.

Both reviewed controller transports preserve a nonempty ASCII token/placeholder
of at most 2048 characters with no character below 33, carrying it unchanged through
private stdin JSON into `Authorization: Bearer ...`; they do no local token signing
or encryption. This is compatible at the string/header layer with the
[current Codex Cloud network-secret model](https://learn.chatgpt.com/docs/environments/cloud-environments):
programs receive a placeholder and the proxy substitutes the real credential for
allowed HTTPS destinations on port 443. Preserve the existing environment-scoped network
secret; do not replace it with a plaintext variable. The worker clears inherited
proxy variables, so its actual proxy path remains separately unqualified; the
fresh task's parent-process GET does not qualify the worker transport.

The fresh task reports default Python 3.12.14 and the mounted saved `e7a82530`
locked environment, but explicit Start preflight has not run. Configuration-call
identity is known to the parent; a platform version-binding receipt is absent.
Thus the exact published-version/runtime binding remains unverified. Environment
updates require Save, Republish and a new task; existing tasks keep their own state.
These are parent-forwarded observations, not API or runtime checks repeated by
this documentation task. No new token, API retry, configuration repair, CI or
Signing dispatch is authorized by this record.

### Current coordinator, Windows QA and D preparation

B's latest coordinator is `5cb1175b094c589f16a335e32b40dd079e9355c8`, tree
`474c70e4d07fc0584b2ae96c676b76bdf3b0b7e9`. The parent reports 106 added tests
passing and clean prepare with network calls zero. C's original 102-case review
found an fsync-time P2 gap; two deadline checks were added and four regression
cases passed. If the remaining window is insufficient, the persisted sending
intent is retained, but it must not be reported as a sent POST. Current actual
POSTs, tag writes and dispatches remain zero. Frozen material `41792446` and
intake `ec31` remain unchanged. This removes the coordinator's dependency on
the offline THUAIXIN environment; real cloud API operation is still pending.
These are offline source/prepare results, not live Signing or dispatch acceptance.

At the earlier Windows QA source milestone, the parent reported published source
[`5c1c39829b0bcccc5cdd1aa2964880e4d7626350`](https://github.com/justintanghx/CostFlow/commit/5c1c39829b0bcccc5cdd1aa2964880e4d7626350),
tree `8956f45f03378b947676b116bc26452f89c4d7c7`, with 376 passing local tests.
C's source-level conditional review passed. Workflow/installation-plan source
integration was pending at that milestone. Latest B now contains the static QA
plan/control source, but whole integration and final review remain pending. No
actual Windows QA has run; installation/upgrade/rollback acceptance remains false. Original successful
Signing and replay proof above is preserved without rebuilding or re-signing it.

D's latest source is `f482dcc4b1de9fd3e93128f6071d1d6b645163d3`, tree
`0c4136c1a17e043a09a25ebdb2fad7400d814955`: 148 related tests passed, and
C's separate narrow 54-case review passed. Both groups of pidfd and error-report
issues are closed. The six actual Compose cases had already passed in 17.59
seconds; they were not rerun. That earlier Compose result does not qualify the
latest whole source for root/cgroup behavior, the actual 900-second aggregate
bound or real recovery. Earlier source `504f7cc03e110c8e4da7323cd1e5010ba21dbc09`,
tree `d1e5d57e9563d28d7c15b23cb4233cbfc5c934c7`, with 780 offline passes and six
native Compose skips remains a historical test invocation, not the current
Compose terminal. Cleanup and oracle interfaces remain implemented.

A single Linux hosted entry bounded to ten minutes and a 1-MiB report is prepared.
A normal dispatch interface is currently unavailable: the connector exposes no
generic dispatch, the workflow registration metadata request was rejected, and
existing `gh auth` status was reported invalid without reading credential values.
No Actions run was added. This is an interface/authentication blocker; it does
not require a new round of ordinary user approval. Do not switch credentials or
routes to bypass it, or rerun Compose just to produce another result. Actual
root/cgroup, the 900-second execution bound and real restore remain unverified.
Backup coverage and complete real recovery acceptance remain false.

The October 5 report's executor was D, not the October 3 worker. No formal ledger
handoff was found. At `2026-10-06T12:31Z`, the activation-plus-Invoke instruction's
tool action was cancelled and did not execute. Keep the cancelled/nonexecuted
terminal and unresolved ledger provenance; do not retry it or imply an activation,
host invocation or restore result. This documentation update performs none of them.

### Platform interruptions and actual recovery

From `2026-10-06T14:10Z` to `14:17Z`, platform model/subscription review errors
and message-send failures interrupted work; platform access recovered at `14:58Z`.
THUAIXIN was offline in the `14:59Z` catalog. Cloud-environment disconnect notices
arrived at `15:10Z`, `15:13Z` and `15:41Z`; B and D each subsequently actually
resumed and published their latest source. Do not describe execution as continuous
or uninterrupted, or mistake a reconnect notice for completed work. The source,
test and terminal facts above are parent-forwarded observations; this task does
not independently replay their platform, API or native operations.

### Unqualified product → D → B integration — local terminal

The later continuation explicitly authorized semantic resolution of the actual fifteen
paths, independent review, focused local checks and ordinary publication to a **new**
candidate branch. The code terminal is `7b95b1dd26a2122d765736e628ee042cc1383c13`,
tree `fa44d4bed963a827972fae8f8fe6031540952262`, clean before this documentation-only
record. The publication target is
`cloud/unqualified-product-b-d-integration-20261006`. This is an unqualified source
candidate for C review; the exact final documentation commit/tree and remote readback
belong to the completion receipt. The immutable docs branch at `e67f70cd` and the
historical inspection below remain separate.

The integration starts at product `be96ac2128ad6cb3553d969e201a1de88d501ae5`,
merges D `f482dcc4b1de9fd3e93128f6071d1d6b645163d3`, then B
`996e9279fd1ff318df2c35ab52a243768a26230d`. Two subsequently forwarded B commits
were applied in order: controls `32d1aaf99743b2e4513363893ab92ad80c6cb7b6`
(tree `09a79782d6e348b6f64731b0e193c8e5777b64b8`), then material
`f2395560c9d3dfa0fe765b4723c2c17de7f65064`
(tree `cf40db5c2f30ab8495cfee074e3fe88d5f5fce61`). Their standalone bindings remain
exact: the material source is f239 and the controlled worker is 32d, rather than this
integrated candidate. No old Signing receipt, payload or native proof was rebound.

The fifteen paths were resolved by their contracts, preserving unrelated product code
and both assertion families. Resolution decisions are:

| Class | Final source decision |
| --- | --- |
| Shared Python | Preserve bounded generic acquisition, byte/hash/origin/ownership/cleanup checks with opt-in Signing and QA intake. Assets and historical diagnostic are byte-identical to f239. The fixture retains typed product diagnostics plus B's shared tool deadline and QA pack mode. Its explicit safe-code whitelist now also contains the fourteen `PAYLOAD_PACK_*` preparation codes; the new mode had otherwise lost its sanitized terminal reason. |
| Four PowerShell files | All four are byte-identical to f239 after semantic review of D and B. Old Rehearse/Sign authorization and ownership/cleanup paths remain intact. HistoricalUpgrade has separate strict inputs and disabled approval; source inclusion grants no new Windows acceptance. Three native C# sources also match D/B. |
| Workflows | Product's native Windows/PostgreSQL `native-minimum-diagnostic.yml` remains byte-identical. D's distinct Linux helper is preserved under `synthetic-helper-controls-diagnostic.yml`, manual-only and unregistered on main; three path-contract references follow that entry. The ten-service workflow retains D's phase/SDK/cleanup controls and product's exact public summary-file equality. Required `ci.yml` is unchanged. |
| Tests and attributes | Import/assertion unions retain acquisition mutations, configuration/Windows paths and transport checks. All three conflicting test modules retain their source test functions; pre-existing authorized test renames/adaptations elsewhere are not new deletions. LF rules are united/deduplicated; public certificate bytes stay binary. |
| Operating docs | Dated unsigned/native descriptions remain historical. Current continuation points here; older branch status does not replace this terminal. |

All 346 protected product/performance files are byte-identical to product P, including
the entire `costflow/`, both performance scripts/configs and `ci.yml`. The launcher,
requirements, Python version, remaining devcontainer files, Windows setup/version
metadata and project configuration also have no diff from P. Product remains
`2.4.7-rc.1`; historical 2.4.6 assets retain their own identity. With no `costflow/`
change, regenerated product documentation is unnecessary.

Fixture changes preserve production assertions: the three isolated Root test modules
initialize the actual Rehearse mode/context and execute the production observer timeout
AST; they check the real default 220-second limit. Ten-service test scratch locations
may use an explicitly supplied absolute, writable, non-symlink parent only after checking
its actual device equals root. The cleanup fixture's source and output use that same
filesystem and copy the exact admitted public image metadata. The real early source/
target filesystem guard, ownership constraints and admitted metadata checks remain.

The saved Python3.13.7 environment compiled **all 1,403 distinct tracked Python files**
with zero errors and no exclusions; an independent reviewer repeated the in-memory
compile. Ruff and conflict-marker/diff checks passed. Final full pytest collection
completed: **16,378 tests collected in54.10s**, exit0. Collection is not a full test run.
All actual tests used an empty inherited credential environment, isolated Qt/cache
settings, retained pytest plugins and synthetic fixtures. Root AST/native contracts used
the retained real PowerShell7.5.4 on Linux, not a synthetic `pwsh` shim or Windows trust
store. The checks below overlap and must not be summed into a unique full-suite count.

| Focused gate | Actual terminal | Raw JUnit SHA256 |
| --- | --- | --- |
| Original four-module117 | **117 passed**, zero failure/error/skip,13.44s | `ba1a4a49b730890842a525b0ff5ae543716f3cb9c05e2e00a9b81cccfc68068f` |
| Transport and retained product diagnostics | **562 passed /7 retained prerequisite skips**, zero failure/error,12.45s | `cf961f278538cc4dfb5d8466cd410812e800eabd28a929c7327b1e17a7641ab8` |
| Native contract batch before fixture adjustment | **2,380 passed /13 failed**, zero error/skip,192.58s | `21104406cd1dd6a1a9de9f4e7533de239c98101e4de76b25c8cd7213be3174d4` |
| Exactly those13 Root fixture cases after adjustment | **13 passed**, zero failure/error/skip,26.72s; same node IDs | `e79690e7977de0fbdebf2925bd164b4de8aea786125499e565cdf72e92fa6ef4` |
| Forward B dispatch/observation/assets delta | **395 passed**, zero failure/error/skip,5.14s | `5f6e512425bc655391c3ae74f4fbecd2b861b8649dee8fbd5820e6915d6217aa` |
| Final ten-service12-module gate | **615 passed /5 scale cases separately exercised**, zero failure/error,181.22s | `329990574b57e368667305a3215690b1db33956ce4cf7257a0c857847d89509d` |
| Four real SDK shapes | **4 passed**, wide/eleven-large/depth128/depth129 fail-closed,8.91s | `cd8bf8a9a3cb567b3ca3a8cc1f1b5b553a4596cce747e0e27af1e957faf69049` |
| Historical SDK311,347-entry shape | **1 passed**, exact49,839-entry selection,51.29s | `2158195cc61eddbe0aadf3847dee6c2c70122297ada4840a95d4cbfb9422820b` |

The immutable before record below remains **108 passed /9 failed**. The earlier raw
JUnit and reproducer did not survive the execution-environment restart; their previously
published hashes and facts remain in e67 and are not described as recovered raw files.
The after117 closes the six conflict-marker and three actual-filesystem failures. Every
new failed/partial attempt and successful raw log/XML is retained in the task's single
evidence directory, including the initial disk-full and missing fixture-metadata failures;
none is promoted to a passing gate. The cleanup fixture's final42-case rerun passed,
then the final615-case invocation completed with exit0.

An additional broader unchanged-D group still has **six same-host restore cases without
passing evidence**. This workspace is UID1000 with no sudo, while those cases require
actual UID0, root-owned public defaults and native watchdog prerequisites. Two ten-service
fixture failures from that same earlier group are closed by the final615 gate. No root
ownership/watchdog assertion was patched or downgraded. The seven transport skips also
remain: six require an explicitly admitted cached real Docker image and one requires the
already-downloaded locked NuGet/Velopack reader. No new native restore, cgroup/900-second,
Windows/DPAPI/desktop, real PostgreSQL or whole-product qualification follows from these
focused local checks.

Two independent read-only reviews of code7b95/treefa44 completed without an integration
blocker: one covered the three shared Python modules, workflows, protected runtime,
test/evidence retention and exact QA bindings; the other covered four PowerShell files,
three native C# helpers and actual before/after Root evidence. Both retained the above
native qualification limits. Product's60 and D's613 historical rehearsal/signing evidence
blobs remain exact. Reviewers performed no external API or native operation and edited
no files.

The QA branch target remains
`refs/heads/qa-shipping-observed-unqualified-20261006-v1`, never the same-named tag.
The17,166-byte static template retains SHA256
`f4aa8b639f4f00cf227f5ffbf88152e751f6fc4ec562d1acdd7013c62bdd8cda`;
the plan retains
`682f34a749ced39d510fb95a98c66aa4f8bdfdb3797ae5146ef8e341ec968e2e`.
An actual dispatch-only preparation was run from a separate clean f239 worktree, verified
its real source/tree, and returned `offline_prepared=true`, `network_requests=0`, no
attempted or confirmed POST, and `ready_for_fresh_budget=false`. Existing payload,
thirteen receipts and Velopack bytes remain bound to their original authority.

All24 local workflow trigger configurations were reviewed. Their push branch filters
do not match the new candidate; there are no create/workflow_run entries, required CI
pushes only on main/master, and the new branch has no open PR in the prepublication API
readback. Operational approval JSONs remain disabled. Publication is an ordinary
no-force new-ref write followed by exact remote head/tree/PR/Actions readback; any actual
write denial stops that write rather than switching routes. No main, B, D, old integration,
docs or activation ref, PR, full CI, Signing run, release, production deployment, host,
grant, secret or budget ledger change is authorized by this candidate preparation.
The saved e7a82530 checkout/runtime remain separate and unchanged. Local ordinary
evidence expires after seven days under the existing storage policy; no historical user
files or worktrees were cleaned to make these checks pass.

### Historical bounded offline integration inspection — no frozen candidate

This task directly verified the authorized CostFlow source refs, fetched only the
three specified source histories into a new temporary object store, and used a
detached temporary worktree. No integration code was published, no source branch
or main was moved, and no CI, production, Signing or Tencent operational API
was executed. Authorized repository reads and docs-only publication are separate.
The rejected `0ad15b7` publication path was not retried.

| Input | Exact commit | Tree | Application version |
| --- | --- | --- | --- |
| Product with retained complete CI | `be96ac2128ad6cb3553d969e201a1de88d501ae5` | `c4ad329de3aba79d2972c484eba53dbb10407a09` | 2.4.7-rc.1 |
| B: `cloud/windows-payload-functional-controls-20261006` | `996e9279fd1ff318df2c35ab52a243768a26230d` | `cd34eb4501c507bf28fb43e486e55b8d8164a52a` | 2.4.6 |
| D: `prep/cloud-report-provenance-correction-20261006` | `f482dcc4b1de9fd3e93128f6071d1d6b645163d3` | `0c4136c1a17e043a09a25ebdb2fad7400d814955` | 2.4.7-rc.1 |

Product/B and B/D have common ancestor
`bf40407d4289af2966c842725a19adfee19d35a8`; product/D have common ancestor
`edff83364208487821f7c90e9efb9a6137283b27`. All three inherit the peeled v2.4.6
commit `095e488d85ac9c5540d8383992054922af42d2c0` and saved `e7a82530`.
Only the product input inherits frozen `550d14fb`; a matching version string
on D is not evidence that it contains the product's later fixes. B changes 77
paths and D changes 781 paths from their respective product common ancestors,
but neither changes `costflow/` or the performance runtime from that ancestor.
The v2.4.6 QA asset names are baseline assets; the candidate binding remains
2.4.7-rc.1. Do not globally replace those distinct version identities.

Git's merge algorithm reported actual unresolved paths:

| Combination | Conflict count | Terminal |
| --- | --- | --- |
| Product + B | 2 | `cloud_velopack_fixture.py` and `test_cloud_release_assets.py` |
| Product + D | 7 | Attributes, two workflows, unsigned handoff and three test modules |
| B + D | 10 | Development doc, four Root/observer PowerShell files, four shared Python/test files |
| Product → D → B analysis | 15 distinct retained paths | Seven inherited and nine second-stage conflicts, with one shared path |

The combination was materialized solely for inspection, without resolving or
dropping any conflict: temporary analysis commit
`dab76c4bbaae277b5a0c32d1e58ef06f4b881510`, tree
`d06464476b6ca0edadd64d3cc52ff88de00f2ebc`. It contains conflict markers,
is unpublished and **is not a frozen or executable complete candidate**.
Its entire `costflow/` tree, both `scripts/cloud_perf*.py` runtime files,
both `.devcontainer/perf/` files and required `.github/workflows/ci.yml`
match the passed product input exactly. Thus this analysis did not overwrite
the previously accepted application/performance implementation; it does not
transfer that acceptance to the unresolved whole tree.

| Conflict class | Actual paths | Minimum reviewable repair direction |
| --- | --- | --- |
| Shared Python runtime (3) | `scripts/cloud_release_assets.py`, `scripts/cloud_velopack_fixture.py`, `scripts/cloud_windows_historical_diagnostic.py` | Reconcile explicit signing-artifact routing, shared download deadlines and payload-QA mode with retained byte/hash/cleanup guards. Review owned-handle exit-time/termination and failure-summary additions as narrow hunks. Do not replace the files wholesale or inherit native qualification for changed guard bytes. |
| Native Root/observer scripts (4) | `Invoke-BoundedPublicRootRehearsal.ps1`, `Invoke-CostFlowCurrentUserRoot.ps1`, `Observe-PublicRootDialog.ps1`, `PublicRootConfirmation.ps1` under `scripts/` | Preserve the accepted ownership/Add/Delete/observer/cleanup semantics and distinguish new caller controls. Changed merged bytes require their actual native verification boundary; old receipts cannot qualify them. |
| Tests (3) | `tests/test_cloud_release_assets.py`, `tests/test_cloud_unsigned_product.py`, `tests/test_server_rebuild_reference.py` | Unite required imports and retain both assertion families, including acquisition/byte mutation and source/configuration checks. Do not delete tests to settle a conflict. |
| Workflows (2) | `.github/workflows/native-minimum-diagnostic.yml`, `.github/workflows/ten-service-cloud-rehearsal.yml` | Preserve the product diagnostic entry rather than overwriting it with D's distinct Linux helper entry; give the latter a reviewed distinct inert entry and update its path contracts. Reconcile ten-service cleanup/CPU/SDK controls while retaining exact pins and admission gates. Keep required `ci.yml` unchanged and do not dispatch either entry here. |
| Attributes (1) | `.gitattributes` | Unite and deduplicate the independent LF rules; retain public certificate binary treatment and exact vendor/migration/lock bytes. |
| Operating docs (2) | `docs/CLOUD_DEVELOPMENT.md`, `docs/CLOUD_UNSIGNED_PRODUCT_HANDOFF.md` | Preserve dated evidence and current source identity, pointing continuation to this single canonical entry. Do not overwrite the current status with an older branch handoff. |

Compilation under the preserved Python3.13.7 environment passed for **1,397
unconflicted Python files**. Six Python files containing conflict markers
(the three runtime and three test files above) were excluded and remain blocked;
this is not complete-tree compilation.

One bounded four-module regression invocation actually ran 117 cases in 15.91s:
**108 passed / 9 failed / zero errors or skips**. Breakdown:
`test_cloud_perf_guards` 53 passed, `test_sync_perf_guard` 4 passed,
`test_same_host_batch_controls` 48 passed/6 failed, and
`test_review_failure_transport` 3 passed/3 failed.
The six workflow-contract failures parse the unresolved workflow markers.
The three transport-fixture failures stop at `ten_service_target_filesystem`:
this environment's `/tmp` device 34 differs from root device 27. The original D
source reproduced the same failure in one bounded baseline test (4.37s);
the relevant runtime and fixture bytes are identical in D and the analysis tree.
No production filesystem assertion was weakened and no fixture was changed.
A future fixture workspace must satisfy the admitted root-filesystem contract;
a different filesystem cannot be silently treated as accepted recovery.

B's `test_cloud_shipping_dispatch.py` collection also failed before running
tests because `cloud_release_assets.py` still contains conflict markers.
The local four-module JUnit SHA256 is
`6b9e7a3e206501be0f9582fa88fbb886d9b0747bb263b1d9bf3c6df98b86b1bc`;
the baseline reproducer SHA256 is
`1e49767cd9d2be8889edd8968d962f55867493378d7720cbc46202ad41cb0673`.
These are temporary local test outputs, not new CI artifacts or native proof.
Tests ran with an empty inherited credential environment and synthetic fixtures;
no real Docker/Compose/root/cgroup/restore or cloud API operation was attempted.
The saved `e7a82530` checkout and Python environment were not repaired or changed.

The executable integration sequence for the next source preparation is:

1. Start a new detached task worktree at product
   `be96ac2128ad6cb3553d969e201a1de88d501ae5`; preserve its application,
   performance runtime, locks and retained required CI.
2. Use `git merge --no-commit --no-ff f482dcc4b1de9fd3e93128f6071d1d6b645163d3`.
   Review and resolve the seven product/D paths by the narrow directions above,
   preserving all tests and inert operational gates, then make a local reviewed
   merge commit. Do not promote old D operating status over this canonical page.
3. From that reviewed source, use
   `git merge --no-commit --no-ff 996e9279fd1ff318df2c35ab52a243768a26230d`.
   Resolve the shared acquisition/fixture/native-observer hunks and their tests;
   the unresolved preview reports nine second-stage conflicts, not a guaranteed
   count after the first repairs. Keep 2.4.6 baseline and 2.4.7-rc.1 candidate roles.
4. Require no conflict markers, complete compilation, source/policy/workflow
   review, the affected shared regressions and full test collection/partition
   inventory without dropped cases. Run filesystem-sensitive fixtures only in
   a task-owned scratch location satisfying the existing filesystem guard.
5. Freeze one clean integration commit **and tree**, then run the retained full
   acceptance once against that exact source. Separate B/D branch passes and
   this partial compilation are not whole-source acceptance. No full CI, source
   publication, main/PR merge, activation or production action occurs in this task.

### Saved environment reconstruction — separate old-source evidence

The parent forwarded completed fresh saved task
`01a1122e-a8ce-7159-9b68-6b2963ff10ea`: Start definition
`6cdc60dd7c90bd8f7f88c8952d311102d6dd5f5a`, actual application
`95fda64de9e06ddd31be23edcf09319dee42740a`, tree
`b95947a2c40e6131159b4c882e0fb7982ac72009`, fixed 5,877-byte material with its
reported SHA check matching. A clean detached checkout was explicitly
initialized; Python 3.13.7, 113 locked dependencies, pip check, doctor,
`SELFTEST_OK` and 53 small contracts passed. Total 5m29.490s includes 158.392s
initialization; repeated verification took 1.120s. Pip cache was disabled, but
saved CPython/system tools were reused: this was not a fully cold machine.
The repository and saved `e7a82530` were unchanged. Automatic platform Start
execution remains unproven; this receipt establishes explicit initialization only.

Direct graph inspection shows 95fda is an ancestor of D (90 later commits),
but neither an ancestor nor descendant of product or B. Its common ancestor
with product is `edff8336`, with B `bf40407d`. Product has 45 commits and 95fda
has 26 commits on their respective sides of that split. Four product application
files differ from 95fda: `authority_access.py`, `cloud_authority.py`,
`financial_ledger.py` under `costflow/app/controllers/`, and
`costflow/app/main_window.py`. The 95fda environment checks therefore do not
qualify `be96ac`, latest `996e9279`, D's new helpers or a whole integration.

### Actual budget and retained storage

The current Signing stage contains exactly five unique jobs: 110/95/66/252/109 seconds,
individually ceil2/2/2/5/2 Windows minutes. Total **13 Windows minutes / 26 conservative
free units**; the Signing validation ceiling of 35 Windows minutes/70 units leaves
22 Windows minutes/44 units. This is not a combined ceiling for later Windows QA.
The parent reports this QA batch's independent reservation as **40**; the same
reservation remains held once and separate from Signing's 35-minute ceiling.
All newly proposed CI has actual runs zero. No QA spend is
recorded here and this document grants no QA execution authority. Older Signing
jobs, product CI, producer and D remain in their existing ledger locations; do not charge
them again. The single48-unit native estimate was settled once to actual14 units for the
last two jobs, leaving no active future Signing hold. This is job accounting, not provider
posting attribution or a new execution allocation.

Storage retains its historical base283,195,432 B and replaces the single189-MiB future
output hold once with actual186,900,163 B: cumulative **470,095,595 B**, cap486,539,264 B
(464 MiB), headroom16,443,669 B. Expired/deleted history is not released; visible producer/D
artifacts are not added again. This cumulative retained accounting is not a fresh visible
artifact inventory or an installer storage allowance.

The QA report artifact allowance is at most 2 MiB (2,097,152 B), separately reserved
and not yet actual storage. The retained 470,095,595 B plus this maximum is
472,192,747 B, below the 464-MiB/486,539,264-B cap by 14,346,517 B. No expired-history
release or duplicate storage charge is inferred.

The latest supplied official snapshot was at `2026-10-06T13:56Z`: remaining
541.7 included units and billable USD0. It is now stale and is not fresh admission.
Earlier `13:08:33Z` included usage 1,458.3 of 2,000/remaining 541.7/billable USD0
and `13:09:50Z` budget USD0/hard stop **Yes** remain timestamped observations.
Earlier `10:01:17Z` usage1,446.7/remaining553.3 and pending252.7/baseline-projection300.6
remain historical accounting, not a recalculated current balance. Keep the same
QA40 reservation; do not add it again. Billing can lag; do not infer posting
attribution, transfers between stage reserves or a fresh run admission. Obtain
fresh resource, account/inventory and exact authority evidence before execution.

### Remaining terminals and minimal continuation

1. **Current Windows installation/upgrade/rollback remains unqualified.** Preserve the
   accepted signed app bytes; prepare the existing pinned installer/update assembly,
   candidate/baseline/rollback hashes and exact wrapper signing/trust scope without
   rebuilding or re-signing the accepted EXE. Latest B contains the static QA plans
   and control source, but the integration inspection below retains15 unresolved
   paths; complete the shared source review and freeze first. Local tests are not
   Windows QA. Use an intended licensed, snapshot-ready,
   interactive consumer Windows target with real nonadmin/UAC and isolated normal
   backend/TLS/auth/PG/worker. Verify fresh install, shipping Update Now/apply/restart,
   background detection/full fallback, cancel/no-drift, uninstall and complete code plus
   DPAPI/config/user-data rollback by independent readback. Hosted Server/offscreen,
   historical2.4.6 and synthetic DPAPI proofs do not qualify this current client.
2. **Complete real backup/restore remains unqualified; backup coverage stays false.**
   Through the existing operator/admin route first verify actual production PostgreSQL
   provider/PITR coverage or the already-operated server/OneDrive export script/config/cron
   and latest complete readable archive. Reuse the existing coverage/oracle/encrypted-copy
   and application-restore gates, not a second backup stack. Capture all non-template DBs
   including `_supabase`, globals/roles/settings, persistent config/TLS/attachments or
   independent absence, exact current/rollback images and an independent source BUSINESS
   oracle in one consistent epoch. Restore to a distinct accepted isolated target and
   verify owner/ACL/RLS/auth/session/worker/retention, migration compatibility and rollback.
   The ten-service synthetic pass, D's latest 148-pass source/54-case narrow review
   and earlier six-case actual Compose pass do not close this terminal. Root/cgroup,
   the actual 900-second bound and real restore remain unverified; the hosted entry
   lacks a usable dispatch interface. Preserve the cancelled 12:31 tool action and
   resolve D's October 5 executor/ledger provenance without a retry.
3. **Cloud control connection remains unqualified.** Fresh Recovery Signing control has
   the requested key. The same secret authenticated the expected owner through
   GET `/user` returned200, but target private-repository metadata returned404. Target visibility,
   network-secret association, worker proxy transport and exact published-version/Start
   binding remain unverified. The safe dot-browser login handoff is awaiting completion;
   ordinary authorization is already sufficient. Do not retry or change credentials/routes
   to bypass the terminal. B's offline coordinator progress does not close real cloud API
   acceptance. The earlier owner `installed_host_only`
   helper/settings screenshots, partial OneDrive observations and disabled exact-command
   preparation do not prove a current caller/host/command/version/ledger pairing or completed
   backup. Use only the existing owner route to read back the exact current command body,
   root/cwd/timeout/parameters/COS, helper version, UID/GID, caller allowlist, associated read
   permission and unconsumed ledger before any separately approved bounded call. Retain old
   failed/consumed invocations; no retry, new TAT/grant/secret, command write or helper install
   is authorized by this document. Host-only installation does not mean cloud-connected.

Windows assembly and existing-backup evidence can be prepared independently; neither
requires another full CI or celebratory signing/replay. Full-scale performance, public
release and production deployment remain later gates. Read current exact refs and guards
before continuing. At this update's direct readback, CostFlow main remains
`916c85b88e7fe1d364d134a846fb624272cb1c58`; both original development refs remain
`95fda64de9e06ddd31be23edcf09319dee42740a`. No PR/main merge, release, production deployment,
binary build, signing task or workflow/policy activation is performed here.
The five-file docs-only commit `ba0b26b4d044867471cb1fc253e7d21239a3915a`, tree
`9e4d7aab86e409d77bef2c3a11852d2d97db1fdf`, was normally pushed to
`docs/cloud-construction-handoff-20261006` and read back exactly, with zero associated
Actions runs or PRs. The subsequent first-artifact binding correction changes this status
page only; it grants no native operation or wider qualification.

## Historical preparation record — October 3–5

This development integration combines unsigned product preparation
`edff83364208487821f7c90e9efb9a6137283b27` (tree
`a70279171c17a624a70c61d885f7278ec65a76a3`) with the selected local preflight
and owner-result changes from `de35c420a206ea4d2c63c2046a25dd1cb9342a6c`
(tree `0504be7ba384c59f64e5e5abe5f907a2dcabd817`). It preserves the preceding
integration's frozen metadata packets and consumed-attempt history. Earlier
runnable OneDrive-client preparation is excluded. Main and the saved e7a82530
checkout/runtime are unchanged. No activation ref is merged or created.

| Area | Configuration written | Synthetic or bounded evidence verified | Actual acceptance still pending |
| --- | --- | --- | --- |
| Unsigned product | Private `2.4.7-rc.1` v5 recipe, legal exact Windows resource names/empty markers, locked-producer metadata rules and retained final-readback repairs; workflow/approval disabled/blank pins; C caller adapted to current B reader | [Pack v5 run37156911118](unsigned-product-approval/run-37156911118.json) passed real build/self-test, one pack and full/portable/Setup embedded payload readback on frozen source550d14fb. Runner reopened3113 transport members; upload is unsigned payload/source/provenance only, with generated installers/packages absent | Independent artifact download, outer/inner CRC and complete byte/hash readback; later account billing readback. Current-RC installation/upgrade needs separately approved retained installer/full assets from the bound payload. Product acceptance, signing/intake, BUSINESS/consumer/release remain false. Existing v5 allocation/ref is consumed; no replay, new pack or activation. |
| Read-only Inno extraction | Source-backed public-input extractor and final output/original-input identity checks | Original source-worker Inno6.4.0 public sample:95 files/15,554,931 bytes;6.4.3 refused; no extracted program executed. Integration repairs have local regression coverage | Actual CostFlow FullSetup/compiler and Windows extractor qualification. The original public sample does not qualify changed helper bytes or the product installer. |
| Windows interaction | Qualified historical source `1cd42f80…` and required observer/asset dependencies; native identity gates retained, nonmodal diagnostics only; workflows disabled/blank pins | [Historical2.4.6 run37155692769 attempt1](qualification/archive/2026-10-03-windows-historical-milestone/README.md) passed Setup exit0, image/updater/version,55 provenance checks, synthetic DPAPI, two distinct cold launches, expected username, two normal owned WM_CLOSE completions, no forced cleanup and three closed handles. Earlier run37134041139 remains a failed pre-Setup record | Current source/candidate, upgrade, rollback, interactive installer, BUSINESS, consumer and release acceptance. Cache-only native trust remains false (`0x800b010a`); synthetic-profile DPAPI does not qualify a current client or consumer trust. No unqualified guard patch, native rerun or CI activation. |
| Existing command and new daily profile | One deferred Content-only update for Shanghai `cmd-580w5nc8`; unchanged20,497-byte body, SHA `76849a4f…`, root, cwd `/`,50s, parameters/COS off. New exact-body/8KiB closed-output caller and v2 activation template are written but disabled | Parent-forwarded old EOF-wire invocation at16:41:33 UTC completed; ledger consumed, execution disabled. New profile rejects historical approval, preserves the consumed old ledger, uses its existing command lock and requires a preprovisioned hash-version record. Missing-directory race and post-lock inode drift fail closed; no implicit directory/lock/seed recreation | Owner-only Content update with exact before/after body/settings readback, separate body/operation acceptance, exclusive new-record provisioning and actual worker/directory/ledger identity. Nothing was host-applied or invoked. Old result `selected_file_unavailable_or_unsafe` has no daily hash or diagnosed cause; no replay/retry follows. UID/GID998 report and `cmd-im4yg8hw` retain separate report-only scope. |
| OneDrive metadata and custody | Retained frozen owner/reader packets, single-writer encrypted-copy preparation and exact native-age/decode checks | Owner V3 at13:33:13 UTC was partial. Forwarded metadata at15:21:06 UTC showed free quota234,397,840,179 bytes and daily size/mtime matching local V3 stat. All V1/V2/V3 attempts are consumed | Actual complete/readable archive hash, common capture epoch, source oracle, coverage, privacy/custody and retention. Hourly key is `not_observed`; token persistence/auth-temp inventory unknown. Select and verify one already-operated private destination, existing age recipients and separate decryption custody. Declared `onedrive:CostFlowBackups` differs from repository `onedrive:costflow-backups`; effective cron route remains unknown. No retry, key/storage creation or credential repair. |
| Ten-service source/configuration | Canonical inert runtime reference, source/build/dependency audit, eight unresolved immutable-image inputs covering DB/auth/Kong/REST/Supavisor/Business/Admin/AI/Projection/Retention; two helper hash bindings refreshed | Reproducible offline audit matches the frozen snapshot. All production parameters remain external/unpopulated; every production reconstruction/image acceptance flag remains false | Actual current and verified rollback image IDs/digests/platform, effective command/env locator/mount/network/TLS configuration and upstream-version compatibility. Product bases/transitive dependencies are not completely locked. Production uses accepted prebuilt images; no on-host build or service start. |
| Complete backup capture | Proposal reuses the existing operator, current oracle/coverage validators and encrypted-copy route; legacy script/schedule unchanged | Repository default exports only `postgres`, lacks globals/`_supabase`/other DB/files/config/attachments/images/oracle capture and can warn on upload failure before its final success message. This is source detection only | Privately inspect actual installed script/config/cron and provider/PITR coverage, then accept one bounded maintenance/quiescence/abort-resume window. Capture every discovered DB, mapped globals/roles/settings, files/config/TLS/key custody, attachments or reviewed absence, current/rollback images and independent source oracle in one stable epoch. Full component/hash/archive readback, exclusive encrypted transfer and separately verified retention are required. |
| Same-host isolated recovery | Separate unresolved decode/DB budgets, root-storage identity guards, network-none/capped container, original-image timeout, owned cleanup; native workflow disabled/blank pins | Frozen `900b738b…` run `37146137477` attempt1 passed real bounded decode, Supabase PG15.8 restore of37 synthetic rows, exact source/target owner/ACL/RLS/policy/sequence/extensions oracle, SIGKILL−9, intrinsic non-OOM expiry and retained cleanup; three exact names absent/decoded file removed. Qualified helper/harness/adapter bytes remain unchanged | Actual production fixed paths/archive/hash/coverage, fresh precheck, decoder identity and decoded bound, cached image digest/ID/platform/startup, measured PGDATA/WAL/index and temporary peaks, accepted reserves/deadlines and narrow wrapper. No native rerun, live decode/container/database trial or qualification of the whole integration tree. |
| Capacity and full-stack recovery | Resource worksheet defines capture/encryption/decode/container/serial peaks; integration corrects capture peak to include original artifacts while tar/ciphertext/verification coexist. Unmeasured production fields remain null | Historical05:38 host sample had1,774,362,624 available memory/13,866,549,248 root-free bytes and failed the15GiB deployment floor. Native CI capacity and3,332-byte decoded fixture are explicitly synthetic | Fresh actual memory/root/Docker filesystem/swap, concurrency, measured artifact/image/PGDATA/WAL peaks, production reserves and existing destination quota/traffic/retention. Serial stages do not discard retained files; subtract only accepted/verified exact disposal. Swap is not available RAM; tmpfs is included in container memory. This host is not an accepted concurrent ten-stack recovery target; production archive fit remains unknown. |
| Application, migration and rollback | Retained current2.4.6 binding, coverage/oracle gates, baseline/checksum-ledger/migration and production deploy/rollback rules | Existing current-snapshot086 and ordinary PG15.8 synthetic15-session/17-restore+TLS evidence remain historical qualifications | Complete restored BUSINESS/auth/pooler/roles/RLS/login/session/worker/retention behavior on a distinct accepted target, full ten-service deployment/migration and schema-compatible image rollback or separately accepted whole-data recovery. Backup readiness, current/rollback images and fresh deployment gates precede mutation. Synthetic cleanup is not production rollback. |
| Signing and custody | Existing exact packet/ownership preparations remain disabled; selected qualified Root runtime/public CA and disabled workflow now present with blank pins and false approval/confirmation/zero-spend | [Root v7 run37167446084](signing-owner-approval/run-37167446084.public.json) passed normal Add/owned Delete/error0, introduced absence, complete baseline preservation and store closure on exact source308e01f9/tree736d54b0. Recovery independently reopened artifact/CRC/hashes, original receipt, two18-condition confirmations and terminal results. Earlier [v4 failure](signing-owner-approval/run-37156983831.public.json) remains historical/unknown | Trusted-client attestation, actual encrypted PFX/custody, exact real-signing packet and accepted trust targets; Sign-mode integration, publisher revocation, outside-runner trust, product acceptance, abrupt-termination cleanup and release. v5/v6/v7 consumed; no new CI, replay or activation. The whole integration tree is not natively qualified. |

Independent integration review reproduced and repaired three late readback
gaps: unsigned ZIP mutation during final input checks, extracted Inno output
mutation during final tool checks, and original public-input mutation during
nested Setup verification. Each now fails closed. These local checks do not
transfer the old native fixture qualification to a changed integration tree or
claim production, installation, signing or recovery acceptance.

The selected restore preparation and immutable native archive are pinned to D
source `fcffc73a126fc8a9037667760a285b2a46990e25`, tree
`9f26f13f64d553cb65df6dcb2b8710355fd3fd2b`. Its qualified code is byte-identical
to `900b738bbbf5b6d82a6e36a118c9b94ca3b59739`, tree
`323d04356f4164050a25a61c1525974a0f913097`; the one local code deviation is a
test fixture's workspace-relative private directory. The
[passed native archive](rehearsal/same-host-native-path-attempt-20261003/README.md)
does not qualify the whole integration tree or production backup. The helper
does not expand `cmd-580w5nc8`, reopen its consumed ledger or qualify full-stack recovery.
C's old `edff8336…` unsigned source still needs the previously documented fixes
and a fresh immutable packet before any separately approved experiment.

The ordinary evidence retention is seven days. Existing packet JSON, native
receipts and approvals remain historical records; this page records the latest
handoff without rewriting their frozen facts. No main/PR/release, CI activation,
server, grant, secret or account change is part of this integration.

The final unified operator package is D source
`c33cd213d8c39db91b10a4b84cc0bff6415e6472`, tree
`503424b945ba46074db372f5a708d3e258eb054d`. Read its
[single deferred operator packet](rehearsal/daily-diagnostic-owner-update-proposal-20261003/README.md),
[ten-service source audit](rehearsal/daily-diagnostic-owner-update-proposal-20261003/source-recovery-audit.json),
[backup repair proposal](rehearsal/daily-diagnostic-owner-update-proposal-20261003/backup-repair-proposal.json)
and [resource model](rehearsal/daily-diagnostic-owner-update-proposal-20261003/resource-model.json)
with the canonical [recovery runbook](RESTORE_PORTABILITY_PREPARATION.md).
These files prepare an existing-owner operation; they do not authorize another
production invocation, activate a caller or apply capture/retention changes.

The parent forwarded a19:28:41 UTC disconnect-recovery check with no observed
file loss. Recovery independently verified the pushed commit/tree and18-file
implementation manifest. The first unsaved interrupted test session is not
counted as passed. D's archived final validation reports461 primary tests and145
successful subtests; integration checks and exact publication readback are recorded
in its separate completion receipt. Neither result adds a native/production run.

For a future authorized owner window, the unresolved private evidence consists
of four bundles: effective current/rollback deployment configuration and images;
complete consistent database/global/ledger capture with independent source oracle;
persistent files/attachments and key custody; and the existing private destination,
quota/traffic/retention plus measured peak resource/abort-resume policy. The narrow
daily command cannot collect those bundles or repair their gaps. Keep every old
consumed approval/ledger terminal and all caller/workflow/policy gates disabled
until their separately accepted operation is concrete and identity-bound.


The selected Windows milestone uses source
`1cd42f80c3f3da4c38a29e965e726d5ba54ec44e`, tree
`6caf4d4b9210ec32af4d875534ada92148962f28`, and separate public fixture
`1a13c9ebe5d68a830b3b8dc8f68b17bb2d64ff23`. Recovery independently checked
GitHub job/steps/artifact metadata, the ZIP SHA and private receipt predicates;
only a closed public summary and immutable bindings are committed. Raw PID/window
logs and screenshots remain private. Activation `9b70f47…` is excluded; main,
source runtime, consumed host approvals and all earlier frozen evidence remain
unchanged. The exact qualified helper bytes are retained without another guard patch.


C Pack v5 implementation `550d14fbfb4d90867b66c639fff75237c456020d`, tree
`836b8ae9d03b987b198cbaef4976bde835dd3bcf`, and outcome
`3f102b26d97ac23fbdf8ff3cad87992dcfa14495`, tree
`61b98edd644820d2f91eb2c7e6f6e449d0263df9`, are selectively integrated.
Recovery independently checked successful Pack and failed Root job/step/artifact
metadata. Pack's outer artifact digest `05a78616…` differs from the runner's
inner transport digest `e643ffd2…`; neither is treated as an independent byte readback.
Raw Root PID/TID/SID/HWND observations remain excluded; the public image contains
only the CA confirmation. Prior failed runs, B's historical2.4.6 milestone and D's
host/native-recovery records are preserved. Main, saved source/runtime, existing
host commands/consumed ledgers, policies and activation ancestry remain unchanged.

## Public Root normal path integrated — October 4

The [current Root review](CLOUD_SIGNING_ROOT_REHEARSAL_REVIEW.md) separates
source308e01f9 normal-path qualification from the combined development tree.
Only public evidence and exact qualified Root code were selected from
outcome958720ce; unrelated signing/owner preparation and raw native identities
were excluded. Earlier failures and all later C/D/B repairs remain unchanged.
Workflow/policy gates remain disabled; no further native execution is authorized.
