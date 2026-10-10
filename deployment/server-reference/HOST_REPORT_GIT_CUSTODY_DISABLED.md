# Fixed host report Git custody — native CLI prepared, disabled

This candidate replaces the platform callback Store with native Git and an
actual Python CLI. It does not authorize state initialization or report
submission. The existing v2 helper, Content, IAM scope, SDK locks and old report
adapter remain unchanged. No service, scheduler, server epoch, helper installation,
new authentication or credential custody is added. `live_custody()` remains a
refusing offline compatibility entry, not a second runtime path.

## Actual entry and activation gate

Use Python3.13.7 in the separate optional SDK environment prepared from the two
original hash-locked files in `requirements/`. Do not install the SDK into the
application's113 locked requirements or repair that application environment.

- No arguments: prepared/disabled status without credentials or network.
- `--doctor`: check Python, both lock hashes, eight installed versions, original
  `_sdk()` imports and the read-only kernel clock. No credentials, Git/TAT
  connection, writes or initialization.
- `--prepare-cache`: explicit read-only preparation for an authorized, existing
  state ref. Only fetch missing immutable objects; no source branch/tag/ref or
  FETCH_HEAD update, SDK credentials, reservation, Invoke or remote write.
- `--live-report`: one fixed report process including Git custody writes.
- `--query-known`: query only the InvocationId in the validated ledger, check
  command settings and return its strictly bound terminal `task_status`. Fresh
  successful output must pass the original validator, including its300-second
  freshness limit, and returns `report_qualified=true` with the report. Stale,
  failed or damaged output returns `report_qualified=false` without a report;
  the bound terminal fact remains visible. Query success describes observation,
  not task success or report qualification. No reserve, Invoke, permit
  recovery, adoption, terminal closure or state write. A returned valid report
  has `custody_written=false`; it does not clear blocked state or authorize
  another submission.

There are no command, instance, repository, ref, InvocationId, force, retry,
clock-provider, factory, bridge, deadline or scheduling flags. Unknown/combined
arguments fail closed. Missing/disabled activation stops live/query/preparation
before Git, SDK credentials or TAT.

The sole runtime gate is
`/workspace/.costflow-host-report-git-custody.activation.json`. The committed
`host-report-git-custody.activation.template.json` is disabled with null
source/epoch/anchor/approval bindings and is never automatically copied.
The record must be an owner-only0600 single-link regular file, at most4096
bytes, with the exact closed schema. Symlinks and malformed bindings fail.
It pins the reviewed clean source commit/tree, fixed operation, epoch/anchor,
and nonsecret references for owner approval, broken continuity, known old
submitter termination, disposition of known unresolved records and the grant
route. The retained `unknown_submissions_resolved_reference` field records that
known-record disposition; it does not attest all unknowable lost history.
These references
attest separately completed owner actions; the CLI does not perform or infer
them from time, empty history or historical success.

## Native Git and original process authority

The fixed repository is `justintanghx/CostFlow`, origin and push URL both
`https://github.com/justintanghx/CostFlow.git`, sole runtime ref
`refs/heads/ops/host-report-custody-v1`. Native Git retains its existing
authentication without reading/copying/logging credential values or config.
The driver never creates or repairs this ref.

Each state tree has only regular100644 `host-report-state.json`, at most2048
bytes: closed identifiers, timestamps, phase and report digest, no report,
stdout, environment, account IDs or business content. The approved ready anchor
has zero parents and explicitly broken continuity. Every successor has the sole
expected parent. Original closed schema, transitions, ancestry, epoch/operation,
rewind detection and4096-successor history gates remain enforced locally with
bounded immutable caches. There is no pruning or epoch rotation.

`ls-remote --symref --refs origin <fixed-ref>` observes its exact40-hex SHA and
rejects advertised symbolic refs. Live/query
require its objects already cached; absent objects return
`CachePreparationRequired`. Only explicit preparation fetches that observed
SHA, with no tags, recursive submodules, refmap or FETCH_HEAD writes. No clone,
hidden cold preparation or retry is performed inside the live process.

An owned temporary pre-push hook checks the server-advertised old SHA against
the expected parent before update transmission. The single exact push uses
non-force, no follow-tags, mirror or submodules. Receive-pack then atomically
compares that old OID during ref update. Both checks are necessary: non-force
alone misses ancestor rewind; the hook alone misses a post-advertisement race.
See [Git pre-push](https://git-scm.com/docs/githooks#_pre_push) and
[reference update requests](https://git-scm.com/docs/gitprotocol-pack#_reference_update_request_and_packfile_transfer).
No REST lease, force-with-lease, `+` refspec, reset, merge or deletion is used.

Each write requires a fresh remote ref exactly equal to the proposal SHA, then
fresh local commit/tree/blob checks against that immutable OID and exact closed
state. A proven hook mismatch grants no permit. Other uncertain push/readback
outcomes preserve proposal SHA, expected parent, phase and request ID, stopping
without retry. Only explicit exact reads can confirm the original claimant's
proposal; a new process never recovers its permit.

`ready/completed -> reserved -> invoke_reserved -> pending -> blocked -> completed`

Both reservation and submission guard are confirmed before exposing an Invoke
plan. Original PID, executor/request and permit SHA must match; the permit is
consumed once before the single SDK Invoke. A fresh pre-Invoke ref read fences
intervening state changes. Unknown acceptance remains blocked indefinitely.
Known results may be queried by another process but not adopted or completed.
Terminal blocking precedes the retained report validator; live success requires
exact completion readback. Secret-bearing, dropped, stale, foreign,
wrong-Content or failed output cannot complete a request. The next on-demand
request waits3600 seconds after confirmed successful terminal time, using the
same epoch and helper; normal reports need no server installation.

## SDK, concrete clock and full90-second bound

The CLI directly calls original `_sdk()` and `make_client()`, reading only the
existing two secure-channel Tencent variables after activation/source/state/
SDK/time checks. Original signing, endpoint/region/version, system CA, no
redirects/netrc/SDK or HTTP retries, response bounds and25-second request timeout
remain. Budgets stay one DescribeCommands, one Invoke, at most12 polls with
5-second intervals. Root/cwd/50-second command, disabled parameters and absent
COS remain fixed. Helper SHA256:
`13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e`;
Content SHA256:
`5d1e40859ed3c4bef70117c0a9925b59c13a79268f8cc64de4b32c86ba3e0320`.

One monotonic90-second deadline starts before activation, source checks, Git,
SDK, reservation and Invoke. The same deadline reaches the original Protocol
and SIGALRM guard, without restart. Owned Git commands take at most10 seconds,
leaving4 seconds for the existing runner's bounded identity-verified process
cleanup. Bounded receipts retain identities/syscall outcomes, no argv/stderr;
cleanup failure does not certify success. There is no automatic live work
outside this bound. Explicit cold preparation and a later requested query each
have their own full90-second bound, never an automatic repeated submission.

Linux/glibc `ntp_gettimex` is used only as a getter: no root or clock adjustment.
TIME_OK, both kernel error estimates within1 second and getter latency within
1 second are required. Paired UTC/monotonic samples reject rollback or drift
over2 seconds, and ledger timestamps cannot move backwards. This measures
kernel synchronization, not authenticated upstream provenance. The actual
clock/control-plane trust still needs owner qualification. A caller-supplied
trust boolean cannot activate this CLI. See
[adjtimex / ntp_gettimex](https://man7.org/linux/man-pages/man2/adjtimex.2.html).

Warm successful fixtures use five pushes and seven ls-remote commands. Known
query uses one ls-remote; polling uses the validated snapshot with zero Git
network commands per poll. These are command counts, not HTTP round-trip or
remote-latency estimates. Actual remote policy/timings remain unqualified. The
90-second deadline may stop any phase; slow/unknown outcomes remain blocked.

## Offline evidence and one-time activation authorization

Focused Linux tests use non-root temporary Git repos, actual optional pinned
SDK imports/models/signing with HTTPAdapter interception and blocked sockets.
They cover native old-SHA/race fencing, exact/uncertain readback, one-use PID
permit, unknown submissions, read-only known query, fixed budgets, terminal
rejection, same-epoch hourly gating, owned cleanup and actual CLI/gates. They
do not qualify live GitHub write policy, actual TLS/IAM/TAT, agent/server or
Windows acceptance. No real state or TAT operations are performed here.

One pending owner authorization must bind reviewed source commit/tree, both
original SDK locks and existing principal/grant route; acknowledge lost-ledger
historical continuity is broken; attest known old callers terminated and known
unresolved records explicitly handled. It authorizes only initialization of the
fixed state branch and zero-parent anchor, the fixed0600 activation file, the
first original-scope report and read-only queries of that same Invocation.
It does not grant all future reports. Later on-demand requests may reuse the
same epoch and unchanged helper, subject to the authorization actually in force
then or a new authorization and the original hourly/one-at-a-time limits.
In that separately
authorized step only, prepare an orphan anchor with existing Git and non-force
push to a previously absent ref. Existing, failed or uncertain initialization
requires exact readback/reconciliation, never replacement initialization. This
candidate has no initialization or activation command.

Trusted authorized writers must not delete or force-rewrite the custody ref;
record observations of controls already in place. New paid repository rules
are not required by this candidate. The TAT principal must retain the reviewed
scope. Raw credentials can bypass compliant callers; a fresh
reader cannot prove unobserved ABA. Lost-owner terminal closure, checkpointing
and exceptional ref repairs remain separately reviewed, without automatic
recovery paths.
