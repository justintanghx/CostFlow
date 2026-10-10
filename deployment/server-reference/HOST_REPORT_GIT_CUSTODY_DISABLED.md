# Fixed host report Git custody — offline candidate, 2026-10-10

This adds submission custody source and offline tests only. It does not preserve
the lost D ledger, authorize an Invoke, initialize a live branch, deploy, enable
scheduling, or establish that live report access works.
`live_custody()` always refuses before I/O. The CLI prints disabled status only.
The existing server helper, TAT adapters, local shared Guard and activation
template remain unchanged. No new machine, service, key or credential custody
system is proposed.

## Exact proposed deployment binding

- Existing private repository: `justintanghx/CostFlow`.
- Proposed dedicated ref: `refs/heads/ops/host-report-custody-v1` (not created).
- Every tree contains exactly one regular `100644` file,
  `host-report-state.json`, at most2048 bytes. No workflow, executable, report,
  stdout, environment, credential, account ID or business content is stored.
- The owner-created root anchor has zero parents and a closed `ready` state.
  Its SHA and a32-hex installation epoch must be approved and pinned separately
  from each32-hex request ID. Historical continuity stays explicitly `broken`.
  An archival success receipt cannot seed the state or confirm continuity.
  This epoch identifies the custody activation; it requires no server helper
  installation, server state, or new argument in the fixed command.
- The current GitHub connector's `create_commit` requires `parent_sha`, so it
  cannot create that zero-parent anchor. After separate explicit authorization,
  bootstrap must use the existing Git `origin` connection: prepare a local
  state-only tree and orphan commit with `git commit-tree <tree>` without `-p`,
  verify zero parents and the sole fixed state file, then non-force push that
  exact anchor SHA to the previously absent dedicated ref. No `+` refspec,
  force, merge, reset, delete/recreate or parent borrowed from main is allowed.
  If the ref already exists, stop initialization and inspect it; if preparation
  or push fails or is uncertain, preserve the evidence and resolve by exact
  reads, without a replacement initialization or credential/permission repair.
- `operation_sha256` binds the retained exact Invoke payload, fixed command and
  instance, region/endpoint/version, command Content/helper/policy hashes,
  root/cwd/timeout, disabled parameters and absent COS. It binds the existing
  v2 helper SHA256
  `13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e`.
  Normal successful reports use that same helper, Command Content and server
  configuration; a new request after the confirmed terminal plus3600 seconds
  needs no helper installation or installation epoch rewrite. A separately
  approved operation-contract change would require an explicit migration.
- Every successor commit has exactly one parent equal to `expected_sha`.
  Supported GitHub `create_commit` arguments use that sole parent and an empty
  `additional_parent_shas` list. `update_ref` uses the exact repository/ref,
  new SHA, mandatory `expected_sha` and literal `force=false`. There is no
  force, reset, merge, delete/recreate or automatic retry path.
- After any write, read back the exact ref, commit, sole parent, closed tree
  and state binding before further action. Unknown write outcomes permit only
  confirmation reads. Confirming a different descendant or an old head does
  not confer invocation eligibility.

The supported connector states that mismatched `expected_sha` is rejected.
The underlying [GitHub ref API](https://docs.github.com/en/rest/git/refs#update-a-reference)
documents non-force fast-forward updates; it does not expose an expected-SHA
body field itself. Do not substitute a raw REST fast-forward call for the
reviewed connector lease. Within the mandatory linear single-parent protocol,
two different children of the same parent are siblings, so only one can
advance a non-force ref. Offline tests use actual Git object creation and
`update-ref <ref> <new> <expected-old>`, whose old-OID comparison is atomic;
they are not a mock implementation of CAS. No GitHub API was exercised.
The request dictionaries are offline review plans, not a deployed connector.
A future GitHub transport must use the actual SHA returned by commit creation
and independently verify its tree, sole parent and state before ref update;
an offline fixture's commit SHA is not a remote GitHub object.
The existing origin push URL was checked as
`https://github.com/justintanghx/CostFlow.git`, without embedded credentials.
A read-only `ls-remote` succeeded and still observed the previously non-force
published QA preparation branch at
`bb9af4975f161c14b0b6f0b160c9e4df719e22ce`; it did not observe the custody ref.
This establishes the existing Git read route and retained prior push evidence,
not fresh permission to create the custody branch. No push, including a dry-run,
or actual anchor/branch initialization was attempted. Branch-specific rules
and current write permission remain to be confirmed after authorization.

## State transitions and process authority

`ready/completed -> reserved -> invoke_reserved -> pending -> blocked -> completed`

`reserved` stores request and original process/executor identity before API
submission. Only that still-running process can advance its reservation.
`invoke_reserved` is durable **before** a one-use offline Invoke plan is exposed;
its `submitted_at` is distinct from the earlier reservation timestamp. Without
a known InvocationId, it remains blocked indefinitely. A lost response cannot
be retried, renewed or cleared by time, an empty history, or a fresh workspace.

An exact readback of a successful write can release the original process's
pending offline plan once. A new client has a new executor identity and never
recovers that permit. It may read a known InvocationId and produce only the
retained `DescribeInvocationTasks` request. It cannot Invoke, adopt the old
request or write its terminal result. If the original process is gone, terminal
closure/handoff requires a separately reviewed explicit reconciliation/fencing
step; this adapter does not automate it.

The original owner persists terminal blocking before running the retained
closed report validator. Failure, bad command/instance/body, dropped output,
COS output or invalid/stale report cannot become successful. Only a verified
success records a report digest and permits a new request under the same
installation epoch. No full report is committed. The shared Guard and its
other callers are unchanged.

## Rate, clocks and anomalous refs

The original user approval states one report at a time and at most one per
hour, on demand. This is still an API submission restriction. The candidate
conservatively waits3600 seconds after the previous confirmed successful
terminal's trusted time before reserving again. A reviewed new anchor likewise
waits3600 seconds after its separately approved fenced cutover time.

`ClockSample.trusted` is a simulation input, **not a live attestation** or an
activation flag. Live use still needs a reviewed trustworthy time source and
rollback/jump checks. Invalid types, untrusted time and rollback stop. No time
value makes an unresolved reservation available to another executor.

Reads verify anchor ancestry, sole-parent transitions, request uniqueness,
operation/epoch, closed state and trees. A previously observed head cannot
rewind. Missing/symbolic/foreign refs, merge commits, malformed/oversized state
and mismatched operation stop. The offline whole-history audit has a4096-
successor budget and stops at exhaustion; it never prunes, resets or rotates
the epoch. A separately reviewed checkpoint strategy is needed before any
longer live deployment; this budget is not proof of permanent unattended use.

These controls coordinate compliant callers only. They cannot prevent a holder
of raw TAT credentials from invoking outside the adapter. Nor can a fresh Git
reader prove an unobserved delete-and-recreate/rewind to identical old bytes
(ABA). The deployment contract must prohibit ref rewriting/deletion and fence
old submitters; no such permission change or fencing was performed here.

## Remaining explicit actions

1. Obtain one explicit broken-continuity authorization for the new custody
   activation epoch and root anchor. Establish the current state of old
   submitters and unresolved/unknown requests; complete separately authorized
   reconciliation/fencing before enabling a new submitter. Past success,
   empty history and elapsed time do not establish clearance. Keep the
   existing13d/v2 helper, Command Content and server configuration unchanged.
2. Verify the existing private repository route and supported connector lease,
   exact default/ref workflow and other trigger behavior, pinned anchor,
   single-parent policy, ref rewrite/deletion controls and trustworthy clock.
   This source contains no real connector dispatch or credential handling.
3. Only after explicit authorization, use the existing Git route for the
   zero-parent state-only anchor and non-force dedicated branch creation,
   confirm exact readback, then enable a separately reviewed live adapter.
   Successor updates remain strictly single-parent connector commits with CAS
   and the sole `host-report-state.json` file. Do not create a PR, merge into
   main, or add a schedule. The connector cannot substitute for the Git orphan
   bootstrap by supplying a fictitious or main parent.
4. Verify the existing agent/helper and exact saved command settings, current
   fixed-report permissions and route; validate the first explicitly authorized
   native report after the custody/connector prerequisites are satisfied.
   Installing persistent server state or changing server configuration is not
   required by this plan. Linux temporary Git tests do not qualify live access,
   server recovery or Windows/Tencent acceptance.

Server per-request identity, server-side deduplication and persistent private
server state are optional additional safeguards, not prerequisites for this
compliant-caller submission custody plan. They would require their own review
and any necessary root deployment/command/hash authorization. The earlier
one-shot helper candidate stays frozen and is neither required nor accepted
through this patch. No optional server safeguard is deployed here.

The new tests import the retained POSIX report model, so they are registered in
the existing `LINUX_OWNER_MODULES`. Windows collection excludes them before
import; Linux retains their nodes. No skip or deleted coverage is introduced.
