# TLS diagnostic v1: cloud acceptance and recovery

One owner-approved cloud acceptance completed on 2026-10-12. Installation used
the separate owner SSH channel; initialization, the single TAT submission and
new-process query used this cloud environment. No user computer or web login
participated in the cloud path. No actual computer shutdown test was performed.

## Accepted installation, command and identity

| Binding | Actual accepted value |
| --- | --- |
| Host | Shanghai Lighthouse `lhins-aj1j9uqu`, region `ap-shanghai` |
| Reviewed executable source | `d16aaa8dc247787aca92bbd1a87cdd99fbd91fe7` |
| Executable source tree | `6c7b80d52d4be4df9b4b064eeb489c351c33def2` |
| Operation SHA256 | `794292dd8b49611163956d03c8d0f8a419270f4d8ab36ed094c10bd8d2e9d85d` |
| New fixed command | `cmd-r4ypm4jm`, `costflow-tls-diagnostic-v1` |
| Exact 165-byte body SHA256 | `2f7a2faddaa445748d6a110d865f53f687fa7c562cdc2d7ef31d8b8857cf89bb` |
| Installed helper SHA256 | `3a10c0eaed946c08950bd2c67c3104e74b3d0d90d4f025900acaf2c778ada0e4` |
| Installed inventory library SHA256 | `768aff809a49947db291c378c28ae5df81f0f73604f490f5a77b4c2881668180` |
| Host approval file SHA256 | `1b65dbbe34762e44675409ffdbac89add6680cfe8b8aac5e22568e7a04b6070c` |
| CAM policy | `CostFlowDotOpsTlsDiagnosticV1`, policyId `289428860`, version `1` |
| Canonical policy SHA256 | `b66f72feec11c291833a46f7849c6365e22654efc22f7a8adeb67ab736a95e5a` |
| Principal | CAMUser `costflow-dot-ops`, principalId `100053394717`, accountId `100049796149` |

The owner-installed helper is `/usr/local/libexec/costflow/tls-diagnostic-v1.py`,
with separate library `/usr/local/libexec/costflow/tls-diagnostic-v1.inventory.py`
and approval `/etc/costflow-tls-diagnostic-v1/approval.json`. Installation receipt
uses source `5b0f6f066dcc031bbf23a9782c4471d709b99a4e`; helper/library bytes remain
identical in reviewed executable source `d16aaa8d`. Files are root-owned regular
nonlinks; helper0755, library0644, approval0600, approval directory0700. The
existing report UID/GID998 performs parsing and serialization after irreversible
privilege drop. Owner-local acceptance at 06:36:02UTC is historical evidence,
distinct from the later TAT report below.

Saved command settings are SHELL/root, cwd `/`, timeout50, parameters disabled,
empty defaults and no COS output. The installed helper reads only the fixed API
public certificate and whitelisted monitor properties; it reads no private key,
business data or arbitrary command. No schedule was created.

Identity provenance: the separate console writer read official CloudAudit for
exact `DescribeCommands` RequestId `9baa6db8-6703-4616-b822-dd01d87ad94d`,
06:55:49–06:55:50UTC. The coordinator forwarded the exact CAMUser/principal/account/
region fields listed above. This establishes the actual injected-credential
request's identity, not an inferred identity from a successful API call. The
original console audit attachment was not copied into this bundle; its supplied
nonsecret confirmation is preserved in the earlier initial-rule evidence.
No STS/CAM probe, new identity grant or credential configuration was introduced.

## Initialized custody and actual acceptance

| Custody/result | Actual value |
| --- | --- |
| Remote ref | `refs/heads/ops/tls-diagnostic-custody-v1` |
| State file/schema | `tls-diagnostic-state.json` / `costflow.tls_diagnostic_custody.v1` |
| Random installation epoch | `84cab7ded77d48c4e6bcd21240db294f` |
| Parentless anchor | `00d7c64000633eef46afe83925ac765d92d3aed0` |
| Anchor tree | `fa5654d1dee28542846384ffd57a35f150a2d4d9` |
| Real kernel-clock initialization | `2026-10-12T07:07:21Z` |
| Accepted Invocation / Task | `inv-t9sgu2g4aa` / `invt-t9sgu2g4ab` |
| Final observed head | `88536c99b77081a5ecfc31cf6f044bca1f525766` |
| Final tree | `f539179a1cb608a108071e90fee93bb27b7aefbd` |
| Final state | `completed`, sequence1, updated_at `1791788935` |
| Validated report digest in state | `023bd9b47a0ed0ad848c8b362f12a451639b672759a49f070ee73594683ef163` |
| next_request_after | `1791792535` = `2026-10-12T08:08:55Z` |

The new ref was verified absent, then published once with a pre-push exact
expected-absent check, non-force push and receive-pack old-OID comparison.
Parentless anchor, exact single100644 state file, canonical blob and closed seed
were read back before activation. Epoch and time are actual initialization
values; neither was derived from a host receipt or backdated. History is
explicitly broken from v2 and follows the six verified states:
`ready -> reserved -> invoke_reserved -> pending -> blocked -> completed`.
No reseed, migration, rollback, unknown retry or second Invoke occurred.

Actual API receipts, all HTTP200:

| Action | UTC response | RequestId |
| --- | --- | --- |
| DescribeCommands | 07:08:49.185931 | `7d694701-d64e-41df-9c4f-058ee6e8a18a` |
| InvokeCommand, exactly once | 07:08:53.764092 | `36b65319-c6c2-419d-9b72-93a14fb9707a` |
| DescribeInvocationTasks | 07:08:55.877358 | `068e2c9e-fefd-41d7-89c6-bf3395646215` |
| New-process query-only task read | Response UTC not separately recorded; verified at07:10:45UTC | `1d252e65-687c-4444-845a-d338ec5fb209` |

At report time `2026-10-12T07:08:54Z`, the fixed API certificate matched
`api.costflowx.com`, valid2026-09-11T10:00:00Z to2026-12-10T09:59:59Z,
fingerprint `33a1fef5f9f4208c269c544efbc6554a849258cb44b89e22112034006dc357ca`.
The timer was active/waiting/enabled, last trigger07:06:38Z. The monitor service
was failed/exit-code with ExecMainStatus2 at07:06:38Z. This successful diagnostic
observed a failing monitor; it does not identify its failed check or prove alert
delivery. These observations are historical, not continuing current health.

New-process `--query-known` returned the same Invocation/Task, SUCCESS,
report_qualified=true at that read and custody_written=false. Remote head before
and after query was identical. Report freshness is limited to300 seconds: later
query can retain the terminal fact while returning report_qualified=false.
The cooldown is a lower bound, not permission or a scheduled next execution.

## Sole executor and retained permissions

Owner approval is `Sentinel_1f402720775c81918044893bebd71153` at06:30UTC. The
coordinator confirms one console writer created this new command without Invoke,
one installer used only local SSH acceptance, and no other arranged task submitted
the new command. This cloud task was the sole authorized cloud submitter for the
single acceptance. Before a transfer, the coordinator must designate one new
executor and confirm the previous executor is no longer submitting this command.

Old v2 commands, custody, files and the five prior policies remain. Coordination
of known submitters for this new command does not globally fence raw credentials
or prove exclusive effective CAM permissions. Saved ID scope does not prove all
Invoke override fields or rate limits are provider-enforced. Keep the fixed
client, exact command/instance, one-use permit and Git CAS; preserve unknown
submission blocking. A past approval or elapsed cooldown is not automatic new
submission authority. No automation or further Invoke was scheduled here.

## Cross-environment recovery: prepared, not yet exercised

Only this selected cloud workspace has a verified active0600 file at
`/workspace/.costflow-tls-diagnostic-v1.activation.json`. Its existence does not
prove another environment has it, has secrets, has Git access, or survives machine
replacement. Migration to a different cloud environment remains **not exercised**.
Remote Git custody, pinned source and these nonsecret receipts are portable;
execution capability must be re-established on that new environment.

1. Use the repository's canonical cloud Start and a fresh dedicated clean checkout
   of the exact **executable** commit/tree above. This documentation successor is
   not an automatic executable source repin. Preserve any existing dirty checkout.
2. Use the existing native Git authentication to the fixed origin
   `https://github.com/justintanghx/CostFlow.git`. Prepare the separate optional
   SDK runtime from the two existing hash-locked requirements; verify its pinned
   versions with `sdk_models()`. Do not add SDK packages to the application's
   locked runtime. Git auth and Tencent secret injection are separate controls.
3. Strictly read the actual remote ref and immutable objects. Validate parentless
   anchor, epoch, operation, single-file trees, sole-parent transitions and current
   closed record with existing `NativeGit`/`Custody`. Require captured accepted
   head `88536c99...` to remain in its ancestry: a missing ref, rewind, foreign
   epoch/operation or malformed history stops recovery. Do not recreate the ref,
   epoch or anchor, or replace the current state with this historical snapshot.
   If the head has legitimately advanced, inspect its actual state and authorization
   rather than claiming the recorded sequence1 is still current.
4. Obtain the coordinator's sole-executor transfer and current authority. Use the
   committed **disabled** nonsecret activation recovery template as binding data,
   retaining the real epoch/anchor and exact executable source. Update reference
   strings only to actual confirmed transfer evidence. After strict remote/source
   verification, create an owner-only0600, single-link regular non-symlink activation
   at the fixed path with the exact closed schema and enabled=true. If an existing
   file or uncertain local state is found, reconcile it; never overwrite blindly.
   Committing the template does not create or automatically enable this file.
5. Reuse the platform's already authorized secret injection for this same principal
   (`TENCENTCLOUD_SECRET_ID`/`TENCENTCLOUD_SECRET_KEY`); do not print values, copy
   credentials from a local computer, discover alternate credentials or configure
   new ones. If the injection or existing Git route is absent, stop recovery until
   the coordinator restores that existing capability. The receipts contain no keys.
6. From the clean pinned checkout, use the verified SDK Python with
   `-I -B scripts/tls_diagnostic_cli_v1.py --prepare-cache`, then `--query-known`.
   These fixed routes do not Invoke; query only the IDs in the actual validated
   ledger. Unknown accepted submission stays blocked; no fresh process can regain
   the old PID's one-use permit or turn a query into adoption/retry. Validate real
   `KernelClock.sample()` before live/query SDK work. Preserve failures and partial
   state, and return exact identifiers/status to the coordinator.
7. A future `--live-report` needs actual new submission authority, unchanged fixed
   bindings, sole-executor coordination, a resolved state and current-clock cooldown
   validation. The initial zero-delay rule applies only to a new sequence0 seed;
   it never resets this accepted sequence1 or any later history.

This recovery path runs entirely in an authorized cloud environment. It depends
on that environment's existing Git route, secret injection, runtime and trusted
clock, not on a user computer being logged in or powered on. Only new-process
recovery in the same cloud environment has been demonstrated so far.

## Durable nonsecret records

- [Disabled recovery template](../deployment/server-reference/tls-diagnostic-v1.activation.recovery.template.json)
- [Actual cloud receipts](rehearsal/tls-fixed-diagnostics-20261012/cloud-acceptance-20261012/)
- [Owner installation and canonical policy](rehearsal/tls-fixed-diagnostics-20261012/owner-binding-20261012/)
- [Identity confirmation and initial-rule review](rehearsal/tls-fixed-diagnostics-20261012/initial-ready-correction/)

Cloud receipt files were copied byte-for-byte against the final SHA256 index.
Report reconstructed canonical bytes have digest `18924b60...`; the custody's
`023bd9b4...` digest hashes sorted canonical report data. These are different
serializations, not conflicting observations. Full nonsecret report, API receipts,
activation readback, seed/anchor objects and all six historical states are retained.
No secret, private key, cookie, business data, production configuration write or
additional paid resource was involved. Source/runtime and main checkouts remain
clean at their existing commits; this documentation is published separately.
