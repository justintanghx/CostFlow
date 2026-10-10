# Cloud-chain development status — 2026-10-10

For **2026-10-09 task startup and migration**, use the
[current cloud handoff](CLOUD_DEVELOPMENT_HANDOFF.md#current-cloud-entry-20261009).
The e7/2c environment sections below preserve their dated evidence/candidate
status; they are not the current 95fda bootstrap or canonical Start definition.

<a id="accepted-retained-unsigned-product-38016567437"></a>

## Actual unsigned CostFlow build and retained package — 2026-10-10

[Run38016567437](https://github.com/justintanghx/CostFlow/actions/runs/38016567437)
attempt1 passed on `e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d` / tree
`8ecb5d37db7643e8ae795536a4a84cde1944d805`, job114108047110;
run528 seconds and job523 seconds. Actual build/frozen SELFTEST_OK, one unsigned
pack, exact full/portable/Setup readbacks and both owned cleanup stages passed.
The parent downloaded and byte/hash-verified the actual outer artifact and inner
package. **Full product bytes are retained in Library**, not merely metadata:
`libfile_959982384bf88191809dd98d3c4071c3`, 209,733,641-byte ZIP, SHA-256
`aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a`.
Real Setup is194,631,839 bytes, embedded full190,170,271 bytes/3119 files/
427,406,447 content bytes. The small readback artifact is separately retained as
`libfile_700be2ee7a988191b471f49c59563077`. This documentation task independently
checks API/Library identities and sizes; body verification retains parent
provenance. Its one small Library download failed without retry.

Build cleanup26772 files/3,048,120,258 bytes and readback cleanup5 files/
818,208,667 bytes completed. Parent billing at02:34:04 UTC was$0, remaining98.3,
account delta15; this is not an exact run charge or fresh future authority.
[Exact evidence and boundaries](unsigned-product-approval/retained-run-38016567437/README.md)
record all hashes and scope. This docs-only integration imports no producer or
workflow. Signing, install, upgrade, product/release and production remain
unqualified. Next work completes portable prerequisites before one consolidated
Windows sequence; no separate unsigned installation run is prepared.

<a id="accepted-native-inno-consumer-38010785140"></a>

## Accepted fixed-public native shared extraction body — 2026-10-10

[Run38010785140](https://github.com/justintanghx/CostFlow/actions/runs/38010785140)
passed once, attempt 1, on exact commit
`86f03d7541251eb497549eebf4a92764b2d4e535`, tree
`9d8eac507dbd92efa1108c79960aec03bdd5fd26`. Registered workflow `375069873`
used `.github/workflows/native-minimum-diagnostic.yml`; sole job
`114090041953` (`native_consumer_readback`) and every step completed successfully.
Run elapsed time was **112 seconds** (00:50:48–00:52:40 UTC), job time
**107 seconds** (00:50:52–00:52:39 UTC); accepted diagnostic time is **4.755 seconds**.

The parent's accepted outer report sets
`native_consumer_qualified/shared_extraction_body_qualified/checks_passed=true`
only for `fixed_public_shared_extraction_body`. One actual reader invocation
used SHA-256 `4da678ffcb0d584ca5c45dc1fd18b1f842e2bfbaad4661c6b9602bfa7e23ce58`.
Backslash listing and exact readback of **95 files / 15,554,931 bytes** passed;
source/tool inputs stayed clean before/after and **108 files were cleaned up**.
Inner phase reports intentionally precede outer cleanup/qualification and keep
their false flags; the accepted terminal scope belongs to the outer report.
Operational CLI, production tool-lock admission, actual Full Setup assembly,
signing/signature production and installation/upgrade remain unqualified.

This task independently read GitHub run/job/artifact metadata and exact source
identities. Original Library `libfile_3ddbf989ec78819184936f125d1e877d` retains
artifact `11652884594`, `costflow-native-inno-consumer-check-38010785140-attempt1`,
**1584 bytes**, API SHA-256
`edefea63cd3a29b25bcc87a113aea85bddf5dcf8c62d6a22f012fa543ad7eea7`.
One supported Library materialization failed with `download failed`; it was not
retried, and this task does not claim independent ZIP-byte/body inspection.
Report-body observations above retain their coordinating-parent provenance.
The parent's 00:54:24 UTC billing readback records **$0 billable**, remaining
**113.3**, account delta **3.4**; that account delta is not a precise run charge
and the snapshot does not allocate another execution.

The status-only successor is based on integration
`f6c6ca48d3b56c0ddae87adc27d62d278a13490d`, tree
`e189b04804aa9c763a10f2b99e51df153ca9ee13`. It imports no diagnostic implementation
or workflow. The integration reader still has SHA-256
`755a801cee5554b099bfbbcb408a9ada4b0f87ebb0e979c1b6c673d140047649`;
86's shared-body qualification does not qualify that entire integration source.
CI stays SHA-256 `b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`.
No Actions, main/tag, tool-lock, signing authority or production change occurs.

The [earlier next-stage record](signing-owner-approval/full-setup-import-20261009/native-consumer-status-20261010/README.md)
preserves the then-missing actual package retention. That gap was later closed
for the exact e175 source by [run38016567437](#accepted-retained-unsigned-product-38016567437).
It does not close signing/install/upgrade or qualify this entire integration source.

<a id="safe-lint-integration-20261009"></a>

## Accepted narrow lint integration — 2026-10-09

Independent review accepted `4a4ddf50365abb43b3216b183e357b25a8b609ef`, tree
`49a0f1276acd990dbb8b6126d22ae9ff64f999fd`, with no blocking code findings.
After readback confirmed integration was exactly
`797fbd798233ff67c6cd4cda71cdcb318aaacae9`, tree
`b4812941d8484d18c82b6554282ab45b462c1a79`, the integration branch
`prep/cloud-chain-integration-20261009` fast-forwarded only that accepted commit.
This documentation successor keeps its implementation and generated SYMBOLS
bytes unchanged; final successor identities and offline checks are retained in
the task's source-bound integration receipt. No broad-modernization commit was
merged.

The patch changes 14 Python files (24 added / 23 removed lines), plus 68 generated
SYMBOLS line references. It makes zip truncation explicit, binds current values
in two synchronously called local helpers, and preserves equivalent file-read,
subprocess-capture and cleanup behavior. All original annotation expressions,
evaluation mode, import order/bindings, runtime Callable aliases, str/Enum
behavior and the previously importable `costflow.split_engine.ProjectMatch`
remain. `FormulaError` retains its original implicit SyntaxError context, with
no new explicit cause. There is no new suppression, lint configuration,
workflow or frozen-artifact change.

Locked Python 3.13.7 / Ruff 0.15.15 reproduce **1978 → 1955 full-repository
findings: only 23 cleared**. Full Ruff still exits 1; 232 frozen findings and
1723 maintained findings remain. The 095e488 incremental gate selects 139
Python files, validates/excludes four frozen archives and checks 135 maintained
files: **592 → 568, zero introduced findings**. The same scope at 797 contains
591 findings; its 23-count reduction is this patch, while the extra one-count
release-baseline difference belongs to earlier integration work.

The accepted safe source passed **208 tests plus two subtests**, zero skips,
in 14.35 seconds. Its metadata check compared 608 exposed objects across 13
Linux-importable changed modules and retained raw annotations, resolved
representations and exposed signatures. The Windows-only benchmark's existing
USERPROFILE requirement was preserved rather than fabricated on Linux.
Library `libfile_b95e3048cbf88191a7504e5f108119a9`, version 0,
`CostFlow-ruff-safe-repair-20261009-evidence.zip`, retains commands, JUnit,
bounded process/progress and cleanup receipts, source comparisons and readback.
These focused checks provide no measured line/branch coverage or complete
product/native/production acceptance.

The earlier `e8adfc33f222f35fee5919036f0b61715e1e47ba`, tree
`a8ed1051a51c429e2442b23c6b18088aa132d8bd`, prepared a 1728-count reduction
(1978 → 250), but is **deliberately frozen and not merged**. Its 544 raw
annotation-map changes, 611 resolved representations and DropdownProvider
runtime-object change did not establish reflection compatibility. That review
is retained in Library `libfile_5f9d75670b0c81919e3503e005af40e8`, version 0,
`CostFlow-ruff-independent-review-20261009-evidence.zip`. A normalized executable
AST or equal semantic type shape does not establish reflection/API equivalence.
The historical "172" lint count still lacks a bound command/version/source/scope
receipt and is not attributed to a tool-version change.

<a id="accepted-native-inno-tools-38000991945"></a>

## Accepted native Inno tools only — 2026-10-09

[Run38000991945](https://github.com/justintanghx/CostFlow/actions/runs/38000991945)
**passed once, attempt 1**, on exact source
`4f4aec62417c92d3ef4c4030d32f13b666b32e11`, tree
`068069d9b108af4f72c6c6431a7aa186f4adfd4f`, branch
`prep/inno-windows-tool-qualification-20261009`. The registered diagnostic
workflow `375069873` ran sole job `114058729936` (`native_inno_tool`). Total run
elapsed time was **96 seconds**, 22:46:15–22:47:51 UTC. Exact-source binding,
fixed-candidate/two CRC readbacks/unsigned public micro compile, bounded summary
upload, post-Python/checkout and complete-job steps all report success.

The coordinating parent's accepted summary records source clean before/after
and **209 managed cleanup observations**. This update independently read GitHub
run/job/artifact metadata and exact commit/tree; the source-clean/209 detail is
from that supplied accepted summary. Original Library
`libfile_c95d7cd989f88191a38f356fe84bad85` retains
`costflow-native-inno-tool-check-38000991945-attempt1.zip`, 1867 bytes.
Artifact `11649241824` has API SHA-256
`2401f2b3d9f50dce5e21f8c3564bd873f8cce87305e8c1e8cdec307d25afefbb`.
Library text read returned no readable ZIP content; one supported materialization
failed and was not retried. This task did not independently inspect/rehash the
ZIP bytes or report body and retains that delivery gap.

Qualification is **only those tools on the exact 4f4 source**. It does not
qualify an operational consumer, the integration successor, actual Full Setup
assembly/extraction, wrapper signature production, signing authority/custody,
installation/upgrade, full CI/cloud-chain or production recovery. No Inno probe,
tool lock, workflow or native implementation is imported by this lint merge.
Existing independently accepted Windows prerequisite, Staging and synthetic
restore sources below retain their original scopes. This task performs no new
Actions run, native tool execution, production access, main/tag change or
permission change.

<a id="accepted-synthetic-encrypted-restore-37986034913"></a>

## Accepted synthetic encrypted PostgreSQL restore — 2026-10-09

[Run37986034913](https://github.com/justintanghx/CostFlow/actions/runs/37986034913)
**passed once, attempt 1**, using registered workflow `375069873` and its sole
job `114008151578` on hosted Linux X64. The exact source is
`6bb7734d24339a4f22133c8e89da57db2362c6d7`, tree
`19fca0fba9637833f5110243075efb75c3bc5efd`, on
`prep/synthetic-encrypted-pg-restore-20261009`. The complete run took **54 seconds**
(20:17:57–20:18:51 UTC); the coordinating parent's accepted job observation is
**50 seconds**. All eight source-bound stages passed:

| Stage | Accepted observation |
| --- | --- |
| Original fresh headroom | Unmodified `real_auth_recovery.fresh_headroom()` passed on the hosted VM. |
| Locked tools and image | Fixed tools and official PG15.8 image verified. |
| Two owned isolated clusters | Separate new source/target PG clusters with an empty target. |
| Fixed synthetic rows and PG dump | Three synthetic rows produced a real custom-format PG dump. |
| Existing encrypted copy | Ephemeral synthetic age material and rclone local simulated remote; ciphertext readback verified. |
| Verified download/decrypt | Existing intake bound ciphertext and the independently expected plaintext hash/size. |
| Restore preserving owner/ACL | Actual isolated target `pg_restore` completed. |
| Independent predefined oracle | Exact rows/amounts, indexes, owner and reader permissions matched. |

The target oracle reports three rows, sum **25.00**, exact ID/amount pairs
`(1,10.25)`, `(2,20.50)`, `(3,-5.75)`, indexes `probe_amount_idx` and
`probe_ledger_pkey`, owner `probe_owner`, reader SELECT allowed and INSERT
denied. Source was clean before/after. Terminal
`synthetic_encrypted_restore_qualified=true`, `cleanup.complete=true`,
`owned_clusters=2`, `ephemeral_material_retained=false`,
`production_touched=false` and **`real_backup_restore_qualified=false`**.
GitHub reports success for the report/upload, post-Python/checkout and complete
job steps. The existing 180-second work / 300-second total budgets, 10-minute job
maximum and 16 KiB / one-day safe-report limit were retained.

Evidence: artifact `11642729143`, ZIP **1208 bytes**, API SHA-256
`be2542256beef51b7d3e0a08c96fe2be78b8d6bcf3d2b3f1d3e700fc77446aeb`;
safe summary **2199 bytes**, coordinating parent's supplied SHA-256
`d8035c5e9478fd2ebde7a908162356c688d05de6a2a66ceb47073bfb9be76ff9`.
Library `libfile_9b0cbe65da2c8191959049e03291f979`,
`costflow-synthetic-restore-37986034913-safe-summary.json`, retains the complete
summary. This update read that complete Library content and GitHub run/job/
artifact metadata; it did not download the ZIP or independently rehash its bytes
or the summary. At **20:19 UTC**, the coordinating parent's billing observation
was **USD 0 payable**. Exact per-run included-unit consumption remains
unconfirmed; 54 seconds is elapsed time, not a billing calculation or another
execution authorization.

The earlier cloud-container attempt at integration `11418620385e51b38ae11ff988fbe9fca05d64ae`
stopped at **`fresh_cluster:hidden_memory_ancestors`**, before any key, dump or
PG container was created. Its original failure remains retained in preparation
Library `libfile_1a4498976d348191b663a96d0f94cf8b`; no gate was relaxed and that
environment was not retried. The subsequent hosted success does not erase the
container visibility boundary or guarantee admission on another executor.

This documentation-only update starts at integration
`11418620385e51b38ae11ff988fbe9fca05d64ae`, tree
`2d8ecd83d006f8316c76b5cfa82bdec488218980`. It indexes the independent 6bb source;
it does **not** merge its specialized probe/tests/workflow or qualify the
integration successor. Real key custody, selected OneDrive/OAuth inputs,
complete component coverage, real-backup semantic restore/migrations/oracles,
production recovery and the full cloud chain remain unaccepted. Separate
Windows and Staging results retain their own source-bound acceptance scopes.
No implementation change, test rerun, new Actions dispatch, production call,
permission change or main/tag/frozen-source mutation is part of this update.

<a id="windows-wrapper-prerequisite-37977065881"></a>

## Accepted Windows wrapper prerequisite — 2026-10-09

[Run37977065881](https://github.com/justintanghx/CostFlow/actions/runs/37977065881)
**passed once, attempt 1**, on hosted Windows 2025 X64. The registered
`native-minimum-diagnostic.yml` entry (workflow ID `375069873`) ran only job
`113977941241`, 18:59:07–19:01:03 UTC. Its exact source is
`048f00a4c1235cc625620f41767d5d135aa4b34d`, tree
`3089bbd17c2107c06e3b9059919a725c7a00a331`, on frozen branch
`prep/windows-native-prerequisite-20261009`; Python 3.13.7 and locked psutil 7.2.2.
The seven exact cases all passed with **zero skips**:

| Exact case | Accepted observation |
| --- | --- |
| `test_atomic_first_visibility_four_phases` | First visible ready/start/done/accepted JSON is complete. |
| `test_atomic_raced_destination_is_preserved` | A competing destination is refused and preserved. |
| `test_atomic_concurrent_writers_have_one_winner` | Exactly one concurrent publisher succeeds. |
| `test_native_normal_tree_completion` | Normal owned process-tree completion and cleanup. |
| `test_native_timeout_reaps_tree_and_blocks_late_writes` | Timeout reaps the owned descendants; delayed writes remain absent. |
| `test_native_parent_exit_reaps_live_descendants` | Early parent exit still reaps live descendants. |
| `test_native_assignment_rejection_prevents_tool_start` | Deliberately injected assignment rejection prevents tool start and cleans the waiting launcher. |

The Job cases retain actual kernel membership, zero-active accounting, PID plus
creation-time disappearance, closed handles and late-write checks. Source was
clean before and after execution. The source-bound summary reports
`native_prerequisite_verified`, `atomic_publication_verified` and
`job_object_tree_cleanup_verified=true`; its actual run/workflow/runner identity
matches the pins above. Post-job Python/checkout cleanup and the complete job
succeeded. No automatic retry occurred. The 120-second test budget is
**cooperative**, with start/end/final checks and no overrun; the outer hard limits
remain 3 minutes for the probe step and 10 minutes for the job. Only the safe
summary is retained, capped at 16 KiB for one day; no keys or signing authority
were used.

Evidence: artifact `11639756922`, ZIP 1962 bytes, API digest
`cef85fb3d987c811260a32656c5aabd99ac42a8613ff1964fbf3c9b04ed37de8`;
summary 1814 bytes, supplied SHA-256
`107360ffad4a0fda396768c03d5ab191195944bd419a479c26344f82d0319f48`.
Library `libfile_e631bd9196608191b735399e9c4b2400`,
`windows-prerequisite-37977065881-safe-summary.json`, version 0, preserves the
summary. This documentation task read the complete Library summary and GitHub
run/job/artifact metadata; it did not redownload the ZIP or rerun tests.

At **19:02:31 UTC**, the coordinating parent's account readback was
**1870.7/2000 included units used, 129.3 remaining, USD 0 payable**. The account
increased by 3.4 units relative to its pre-execution observation. That is an
account-level observation, not independently attributed per-task billing or
authorization for another run.

This update starts at integration `4e59709705e4c125b6d9dabb2cdd5ddb106c1240`
and changes documentation only. Exact file SHA-256 comparison with the tested
048 source gives:

| File | Tested 048 SHA-256 | Integration 4e SHA-256 |
| --- | --- | --- |
| `scripts/cloud_wrapper_checkpoint.py` | `5c1404079608015f2cbaad329349545ca260da59984be30a4f9c39a1617bc6df` | `d1425beb04e54929cf59d0a8863ab509a46c600317d5bc10d0e8e10eb0c12823` |
| `scripts/cloud_velopack_fixture.py` | `6095ec6f847a2cb712723197ccce23d9ce13131f2b6d8f634efb30b9d5dbf22c` | `7f21a3c8b9b5554bfc24eea0bc029d04ba7650c2a1123c19c75d797903475f38` |
| `scripts/cloud_full_plan_preflight.py` | `94f30c219bfb4a11db186c1770bd7bb42b1e73520a73defdfce4ee61f8a45e28` | identical |
| `scripts/pytest_file_checkpoint_plugin.py` | `aed5663096e1e17047c7795ba17402b783a1e5b01cc70f0ea0a4707fea8243f6` | identical |
| `scripts/windows_wrapper_native_probe.py` | `88bd4fb3b5f7f230c47d560d4df751e70f1fb8c0da31245b89e1d89cad8d0d9b` | absent |
| `tests/native_windows_wrapper_prerequisite.py` | `f7611a31cd8ba887d0790f83bed0e3fb73219f3499dc3fb87e6943e52cfde388` | absent |
| `.github/workflows/native-minimum-diagnostic.yml` | `570b000052ed9146a878cc4e6f09cda200ba084b473ac27002b17656f07de0e1` | `7156b02bfdf8a007eb8a2d27b87396a27725539e8bc89e4aa63c6e3dc4a29050` |

Shared preflight/progress bytes are unchanged, but that parity alone supplies no
whole-integration qualification. The wrapper/packer files differ and the probe
runner/tests are absent from 4e; this run therefore **does not qualify 4e or this
documentation successor**. Original Staging S/K and other accepted sources stay
bound to their own evidence. Real signing, vpk callbacks, Full Setup,
full CI/cloud-chain and production acceptance remain false/unaccepted. No
implementation/workflow change, test rerun, new Actions dispatch or frozen-branch
mutation is part of this progress update.

<a id="latest-ten-service-staging-20261009"></a>

## Latest accepted Staging gate: bounded ten-service Staging — 2026-10-09

The coordinating parent's accepted execution summary marks the single
[run37961551103](https://github.com/justintanghx/CostFlow/actions/runs/37961551103)
**passed for the bounded ten-service Staging gate only**. Its one job took
6 minutes 22 seconds; the complete run took 6 minutes 27 seconds. Construction K
is `58becaff214cc3f5a471b6863f024e14bbf8a724`, application source S is
`a8e49b8d3d0f79d2ce1b5a0d64c80147a5f747a0`, and source tree is
`2ffce31f84ebc2cfd0b2943e775813423b86a452`.

| Accepted observation | Result and boundary |
| --- | --- |
| Concurrent ten-service snapshots | Both snapshots normal; OOM and restart counts 0. |
| Shipping authentication/session and Admin operations | All 15 authentication/session cases, Admin operations and rejection checks passed. |
| Independent SQL/provider amount | Both read 50.00. |
| TLS and retention | TLS 1.2/1.3 and staging retention passed. |
| Runtime and final owned cleanup | `runtime.cleanup_complete=true`; total cleanup complete, 65 owned images removed, 6 original images preserved, no terminal cleanup errors and no production calls. |

Two command observations have `returncode=1`; their causes have not been
verified. The accepted final cleanup does not mean every intermediate command
succeeded. Final destruction of GitHub's temporary VM was not directly observed.

Evidence index: Library `libfile_e42babac109881919cebd24797e4c777`,
`ten-service-cloud-summary-37961551103.zip`, 5286 bytes; supplied SHA-256
`37271081b545e409037d4e5bb046a4276c690bddcac715a57c84f6b365a7b801`.
Library read-only metadata confirmed the filename/size; one supported download
failed and was not retried. This documentation update uses the supplied accepted
summary; it did not independently recheck ZIP bytes or that hash.

At 16:55 UTC on October 9, the account observation was 1867.3/2000 included minutes,
132.7 remaining, an increase of 7 minutes from the preceding observation, and
USD 0 payable. This is account-level evidence, not per-task billing attribution
or authorization for another run.

This result remains bound to the original S/K/tree. It does **not** cover the
Windows preparation merged at `f8defc81a9f13bb0422fad7bc91cd62f69af8729`, its
documentation successors, current signed payloads, real signing, installation
or upgrades, or production recovery. Production recovery qualification remains
false; the full cloud chain, Windows/release/consumer qualification and the
remaining real-input/recovery gates stay open. No test, new Actions run or
implementation change was performed for this progress update.

<a id="encrypted-backup-intake-preparation-20261009"></a>

## Reviewed encrypted backup intake preparation — 2026-10-09

Reviewed source `84ec2ac2548919dc88d78502fb2f65eac446d828`, tree
`8104651d8225105ab8a8f3733d39125f17661315`, adds the bounded
[encrypted backup intake adapter](../scripts/encrypted_backup_restore.py) on
base `f8defc81a9f13bb0422fad7bc91cd62f69af8729`. It reuses the existing
encrypted-copy receipt, age/rclone format, managed process runner and private
file/hash/tar validation. Default local plan performs no download or restore;
explicit fetch verifies ciphertext and independently expected plaintext hash/
size before publication. Only a reverified PGDMP may enter the retained current
staging restore **plan**, preserving owner/ACL and existing source gates.

The source's **118 focused tests passed in 14.05 seconds**, including synthetic
integrity/format, wrong-key, truncation/size, traversal, target collision,
interruption and cleanup failures; native age 1.3.2 with ephemeral synthetic
keys and the rclone local backend passed. Its 095e488 incremental Ruff check
covered 122 Python files with zero new diagnostics. Library evidence is
`libfile_83de5778a23c8191a96047545dcd572b`, version 0,
`CostFlow-encrypted-restore-adapter-20261009.zip`; locally verified SHA-256
`2c157681f42e3f9d1e013da9980759f4a7356784c71c0e7f1336fa2d671fade1`.
Library creation succeeded; remote ZIP bytes were not independently read back.

The ordinary integration onto `6a1e29be26773536264a70ccdfd417b080fe033c` had
no conflicts and retains the exact reviewed implementation/test bytes. It
reuses those 118-test results rather than repeating them; integration checks
are source parity, compile/import/CLI compatibility and Ruff. The Staging
run37961551103 record and original S/K qualification above remain unchanged.
Real key custody, selected OneDrive object and OAuth refresh compatibility,
full component coverage, PostgreSQL semantic restore/migrations/oracles and
cleanup remain **unaccepted for real-backup inputs**. The subsequent independent
[synthetic chain](#accepted-synthetic-encrypted-restore-37986034913) is accepted
only within its own exact source and scope. No real backup/provider access, restore, Actions,
production call, permission change or operating-ledger change was performed.

<a id="disabled-signing-wrapper-integration-20261009"></a>

## Reviewed disabled Signing V8 and wrapper preparation — 2026-10-09

The integration starts at `d92906d506222f604241cfb806a68e2b34af891c`, tree
`606e6ae280b58e873e931025038f3665b20fc269`, and ordinarily merges reviewed
source `f0101e27284fa83256bd9f5ec661ee9bc1f38eed`, tree
`7e431987a1d7262101998fdf8d7c05ac140d08d8`. Their common ancestor is
`a8e49b8d3d0f79d2ce1b5a0d64c80147a5f747a0`. The complete incoming difference
is confined to signing preparation/source evidence, wrapper code/tests and their
LF pins. No obsolete total-progress document is imported. The earlier blocked
reference records remain dated provenance for the V8 package, not current status.

The ordinary merge has **no conflicts or handwritten code resolution**. Current
Windows source/intake/receipt adapters, the controller/application source alias,
encrypted backup intake and restore-plan adapters retain their exact target bytes.
The reviewed wrapper and V8 preparation retain their exact source bytes.
The fixed native EXE signing target and existing producer/CI/history gates remain;
all V8 execution authorizations and wrapper enabled/import/signing/promotion
switches stay false. Unresolved producer installation/tag/CI/authority pins remain
pending, never inferred from a preparation commit.

The [V8 rebind](signing-owner-approval/fixed-producer-ci-rebind-20261009/README.md)
and [wrapper checkpoint](signing-owner-approval/wrapper-checkpoint-20261009/README.md)
are offline preparation. Wrapper code includes current-invocation acceptance,
owned process/deadline handling and atomic no-overwrite JSON publication. It
imports independently bound signed public artifacts only after native validation;
it implements no signer or credential custody. The current-source Windows QA
entry still omits wrapper opt-in arguments and emits unsigned-wrapper metadata.

Existing 39-case V8 and 133-case wrapper/packer evidence retain their original
source identities; the 17-case atomic-publication result supplements the reviewed
f0101e27 endpoint. Integration preserves that endpoint's bytes and reuses these
bounded results without claiming a new full-suite pass. Integration adds
only eight selected current-source/packing interface checks plus AST/import/API
compatibility and source parity checks. Their scope and hashes are recorded in
[integration validation](signing-owner-approval/wrapper-checkpoint-20261009/integration-20261009/validation.json).
The historical Staging S/K/run37961551103 qualification remains unchanged.

**Complete signing and cloud delivery remain unaccepted.** At this preparation
stage Windows atomic rename/Job cleanup still needed native rehearsal; the later
048 source's bounded success is recorded [above](#windows-wrapper-prerequisite-37977065881)
with its exact-byte integration boundary. Locked vpk callbacks and
PowerShell/native PE/SIP/leaf/root/RFC3161/revocation/timeouts remain unaccepted.
Actual wrapper signature production,
Full Setup compiler/extractor/build/signature chain and consumer installation/
upgrade/rollback remain unimplemented or untested and unactivated. No Actions,
signing, trust mutation, main/tag/permission change or production operation is
performed by this integration. Product/domain code and generated docs are unchanged.

<a id="latest-qualification-native-ten-service-synthetic-chain"></a>

## Retained qualification: native ten-service synthetic chain — 2026-10-06

[Run37412719979, attempt1](https://github.com/justintanghx/CostFlow/actions/runs/37412719979)
**passed**, including main execution, first owned cleanup, evidence upload and
terminal gate. Source S is `53044c1bd3c1dcb22df6f367e06d5e6de28e6fe2`, tree T
`30918ba1fef008d296b4b1c761b3034cabc52230`; construction K is
`b636370569fe572a29279fad7b61880199124396`. The job ran04:14:19–04:19:55UTC,
336seconds. The original public summary and138-check read-only audit are retained
in the [existing cleanup-wait evidence directory](rehearsal/ten-service-cleanup-wait-20261006/README.md#accepted-native-ten-service-run--2026-10-06).
That record binds the exact run/job/artifact, raw bytes/hashes, public oracles,
two concurrent ten-service snapshots, image/resource limits and positive cleanup.
Private native receipt/proof contents were not uploaded or independently downloaded.

This closes the bounded synthetic exact-image ten-service protocol/SQL/TLS,
Admin/MFA/session, worker/import and retention gate. It does not qualify actual
production backup coverage/custody, production images/configuration parity,
real-data isolated application restore, migration, deployment or rollback.
Those remaining actions use the [existing owner recovery page](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#read-only-recovery-inventory--2026-10-06).
The [current operations readback](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#verified-existing-operations-routes--2026-10-06)
also confirms the existing backup-command settings GET works; both execution
ledgers retain terminal submissions. Backup is one-shot; host-report is hourly,
so its old terminal record alone does not bar a newly authorized refresh. No
current restore/file-execution route is verified.
Its [next supported isolated step](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#next-supported-isolated-recovery-step--2026-10-06)
now uses the existing offline worksheet with unknown-preserving arithmetic and
the retained local decode/component/oracle/cleanup path. Actual host/file/DB
execution and remote-object download interfaces remain separately required;
no production qualification or additional cloud run is inferred.
The [one-approval same-host proposal](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#one-conditional-approval-for-same-host-recovery--2026-10-06)
now fixes the complete private serial batch, three PG/helper resource profiles,
source-epoch independent oracle, hash derivation policy and exact failure cleanup.
The retained helper now implements the offline serial batch and bounded source
projection interface; the original36 checks remain historical proposal evidence. Historical
October5 available RAM/swap fail even its smallest profile and require fresh
measurement. The current50second TAT/90second client cannot execute the batch:
the small fixed900second carrier/receiver extension and its hard-limit/cleanup
proof remain required before a concrete executable acceptance. No new permission,
TAT modification/invocation, backup read, host resource creation or data transfer
occurred; actual production recovery/deployment remain unqualified.
At11:31:33UTC the unchanged fixed host-report refresh returned local
`ReportActivationBlocked`, with zero cloud calls and unchanged ledger. No fresh
memory/disk/swap was obtained; historical values remain stale. The owner page's
[refresh result and smallest next action](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#host-only-refresh-stopped-at-the-current-activation-gate)
distinguish the hourly report from consumed backup and list phase-specific
memory/serial/disk alternatives plus the still-missing900second TAT carrier/private delivery.
The next report prerequisite is explicit executor designation and actual
state-continuity reconciliation; current instructions permit no report or
activation. No backup, alternate identity, command/configuration/permission
change or restore was attempted.
The read-only root-cause audit found D loaded the deliberately inert published
template, not a proven expired private worker activation. The parent's original
history correction confirms October5 `inv-u9h4ru0nx7/invt-u9h4ru0nx8` was executed
by D under a bounded one-report instruction; October3 task
`01a1012d-4ad2-7008-a73f-5dae611d601c` has an older ledger and has stopped all new
reports. There is no located formal handoff record between them, so the former
"sole current worker" attribution is withdrawn. Current designation and
continuity remain pending; preserve both original states and do not copy/reset
ledgers, invoke or activate private/public configuration. The [owner page's
provenance table](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#host-only-refresh-stopped-at-the-current-activation-gate)
records the exact original turn/result/instruction identifiers. A cancelled
recovery-instruction delivery has no confirmed receipt and no execution authority.
The [offline supervised-helper preparation](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#offline-supervised-helper-preparation)
adds opt-in cgroup controls, detached EOF/deadline cleanup, independent normal
completion absence and closed terminal handling to the retained restore helper.
Linux pre-entry page accounting requires an unmeasured conservative704MiB helper
reserve, raising the smallest proposed memory gate to2304MiB; the old384MiB
budget stops rather than being silently expanded. Native kernel enforcement,
fixed900second carrier/delivery and real matching-capture inputs remain
unqualified. Whole-batch observation/decode supervision and a closed monitored
write manifest are implemented offline. The controller shares810+90seconds,
retains the global lock through detached cleanup and rejects wrong-SHA/foreign
files. The source-oracle interface binds all databases/six components to the
independently expected capture and SQL/output/source hashes before decode.
Owned local zstd/exec/fork fault tests use injected host/Docker facts and simulated
controls; physical helper cgroups, Go-under-worker-limit and daemon/PGDATA peaks
remain open. That504f7cc offline implementation operated no Tencent server or
helper cgroup; production recovery/deployment remain unqualified.
The [native Compose follow-up](SAME_HOST_RESTORE_DIAGNOSTIC_PREPARATION.md#native-compose-follow-up-and-current-executor--2026-10-06)
closed the six explicit cached-image opt-in skips:6 passed in17.59seconds, all
owned containers absent, no image acquisition and final daemon0containers/6images.
This proves only shell/fail-stop and health ordering under the retained tiny
container settings. The current cloud workspace's non-root, readonly/non-initial
cgroup mount and missing pinned PG15 block the full native batch. The owner page
now has one implemented manual<=10minute hosted control entry and one exact
continuous on-site batch separating scoped permission from technical prerequisites.
The existing native runner's `--batch-controls` uses synthetic processes/files and
the unchanged helper limits/watch/cleanup; zero images/containers/databases,
closed16KiB receipt and1day retention. The preparation branch reuses the already
registered `native-minimum-diagnostic.yml` filename as a Linux branch variant;
main's entry and accepted workflows remain unchanged. No dispatch occurred.
Offline directed checks passed; native cgroup execution, full900second elapsed
expiry, TAT carrier, production fit and capture/application/rollback qualification
remain open. See the [implemented controls](SAME_HOST_RESTORE_DIAGNOSTIC_PREPARATION.md#implemented-manual-native-controls--preparation-only).
The [independent-review corrections](SAME_HOST_RESTORE_DIAGNOSTIC_PREPARATION.md#independent-review-corrections--preparation-only)
bind watcher signals to pidfd and guarantee finally attempts resume independently
of controller wait; gate-bound nofollow report readback preserves the original
cause and publishes a new safe copy. Six added regressions failed on9c33244e,
then54 controls cases passed; the final related modules passed148 tests,0 skips.
A real owned-child pidfd test passed on the existing
system interpreter; root0600 readback could not run locally without sudo. Code
checkpoint776b0ed8 is published; no dispatch or production operation occurred.
No further ten-service rerun is requested or authorized. The current accepted
scope is listed above; this October6 section and the dated records below retain
their own identities.

## Retained Linux milestones and remaining gates

The cache-independent Linux native service chain passed on a clean standard
Ubuntu 24.04 GitHub runner in
[run 37054229004, attempt 1](https://github.com/justintanghx/CostFlow/actions/runs/37054229004).
It built official PostgreSQL 15.8 source into a private prefix, obtained verified
official GoTrue 2.189.0 and PostgREST 14.12 release artifacts, and exercised the
shipping Business/Admin authentication and persisted session lifecycle. Runtime
inputs came from GitHub, the existing dependency locks and pinned official
artifacts; the saved executor's Docker image, extracted binaries and hidden task
state were not inputs. This closes the bounded Linux-native auth/session gate.
It does not complete the full cloud qualification or a release.

| Gate | Current evidence and boundary |
| --- | --- |
| Cache-independent Linux native auth/session chain | **Passed.** Ten PG checks, six provider/Admin/PostgREST/SQL component checks, all 15 shipping session checks, 69 auth migrations and six least-privilege roles. Five native services, the PG supervisor/foreground/group/detached workers, loopback listeners and owned PG/artifact roots were positively cleaned up. |
| Exact Docker/Kong/Supabase ten-service stack | **Passed bounded ten-service Staging gate** on the [October 9 original S/K/tree](#latest-ten-service-staging-20261009): two normal snapshots, OOM/restarts 0, 15 authentication/session cases, Admin operations/rejections, SQL/provider 50.00, TLS 1.2/1.3 and staging retention. Runtime/final cleanup complete, 65 owned images removed and 6 original images retained. Two intermediate returncode 1 observations remain unexplained; final temporary-VM destruction is unobserved. The [October 6 original successful summary and safe audit](rehearsal/ten-service-cleanup-wait-20261006/README.md#accepted-native-ten-service-run--2026-10-06), [earlier four-container pass](rehearsal/container-auth-qualified-20261002/README.md) and [failed compatibility history](rehearsal/container-auth-20261002/README.md) retain their original bindings. New Windows preparation, actual signing/installation/upgrades and production recovery remain unqualified. |
| Synthetic database restore and native API loopback TLS | **Passed on the existing owned PG cluster.** Frozen `aaee1dc` passed all15 session checks in13.989seconds, exit0. Its443,147-byte private custom dump restored143 auth/public tables,160 rows and74 migration ledger entries with strict logical schema, data, ownership/ACL/RLS, policies/functions/sequences, database/default settings and existing roles matching. Real provider/REST/SQL and shipping Business/Admin readback passed TLS1.2/1.3 plus certificate/plaintext/bearer rejection; final SQL proved restored-session revocation while the retained source stayed active. Six PIDs/listeners, four containers, one network and private files were absent after cleanup. [Failed and passed originals plus hash index](rehearsal/synthetic-restore-tls-20261002/README.md) remain distinct. This same-cluster receipt alone does not qualify fresh-cluster reconstruction; the separately qualified synthetic path is below. Production globals/restore remain unqualified. |
| Fresh synthetic PG cluster reconstruction | **Passed bounded synthetic cold-image qualification.** [Run37082582776, attempt1](https://github.com/justintanghx/CostFlow/actions/runs/37082582776), activation `47c9943d`, frozen source `f83fe16b`/tree `940a1e88`, completed in132seconds. Four exact official images were initially absent, acquired once and removed; distinct source/target PG identities, all15 provider/shipping session checks, all17 fresh proofs and TLS1.2/1.3 passed. Ten tracked processes, eight containers, two networks, eight listeners, owned private files/directories and all four image references/IDs were positively absent. [Original four receipts and hash index](qualification/archive/2026-10-03-fresh-cluster-qualified/README.md). Earlier saved-executor resource block and first hosted setup failure remain separate failed evidence. This does not qualify a new physical server or production globals/backup. |
| Production backup and isolated application restore | **Unqualified.** Earlier tiny synthetic API/worker, dump/restore and 086 rehearsals retain their own evidence. Actual backup provenance/coverage, approved isolated target, current expected BUSINESS manifest and executed application/rollback readback remain required by the existing restore gate. The production server rebuild definition remains inert and reference-only. |
| Current signed Windows candidate and release | **Current release unqualified.** Historical run37075156076 completed55 provenance checks, native SignedCms and synthetic DPAPI seed/read. Native OS trust was false (`0x800b010a`); the retained SmartScreen process guard then blocked before Loopback/Setup/product UI. Visible prompt state is unknown. [Original45-record evidence](qualification/archive/2026-10-02-windows-historical-diagnostics/INDEX.json) preserves those narrower passes without qualifying current signing, interactive GUI/UAC, installation or upgrades. The later [historical2.4.6 milestone](qualification/archive/2026-10-03-windows-historical-milestone/README.md) passed bounded Setup/two cold launches on exact source1cd42f80, with synthetic DPAPI and owned normal closure. Native cache-only trust remains false; current source, upgrade, BUSINESS, consumer and release remain unqualified. |

The [synthetic restore and native API TLS continuation](rehearsal/REAL_AUTH_REHEARSAL.md#optional-synthetic-restore-and-native-api-tls-continuation)
is now runtime accepted on frozen
[`aaee1dc22fb5d2e54a3e0d96ac00e22587470b0c`](https://github.com/justintanghx/CostFlow/commit/aaee1dc22fb5d2e54a3e0d96ac00e22587470b0c),
tree `25321a24a3bf34e09117559cebbc4303c8bf71f6`, in the existing cached executor.
The first `07fff1ec` extension run remains failed:13.85seconds, exit2, snapshot
mismatch after dump/restore, before activation/TLS, with both acceptance flags
false and complete cleanup. Its exact differing field was not retained. The
passing run recorded15 physical column-number differences in `auth.oauth_clients`
and `auth.saml_relay_states` while all surviving-column logical contracts matched.
This establishes why logical restoration needs that comparison; it does not
rewrite the earlier receipt's missing diagnosis.

The bounded closure now passed is [fresh synthetic cluster reconstruction](rehearsal/REAL_AUTH_REHEARSAL.md#fresh-synthetic-cluster-reconstruction).
The separately authorized hosted first attempt
[37081212239](https://github.com/justintanghx/CostFlow/actions/runs/37081212239)
on activation `3b3723a1` and frozen runtime source `af25315d` failed during setup:
locked dependency installation and pip check passed, then doctor rejected an
unsupported workflow `--venv` argument with exit2. Image acquisition, resource
preflight and all container/restore execution were skipped; no receipt artifact
was produced. This remains a failed setup attempt, not a restore failure.
The [failed-run archive and focused ordinary repair](qualification/archive/2026-10-03-fresh-cluster-setup-failure/README.md)
preserve that scope. The corrected real doctor invocation and68 focused contracts
passed locally. The separately approved corrective activation `47c9943d`
then passed [run37082582776](https://github.com/justintanghx/CostFlow/actions/runs/37082582776),
using exact repair `f83fe16b06dafd404153ea9c78b920ebcfda9ead`, tree
`940a1e886a710d9e80c9a3f7feda826a7ba3f62e`. The
[original passing receipts](qualification/archive/2026-10-03-fresh-cluster-qualified/README.md)
validate all retained proofs and positive cleanup. No resource/security guard
was relaxed. The ordinary workflow remains disabled; both separately approved
activations are consumed and no further automatic retry is authorized.
A separate owned target stack reuses the same exact images, reconstructs only
known synthetic roles/memberships/settings and existing per-run passwords, restore
the private database dump, prove a different PG system identifier, and repeat
provider/API/TLS/session readback. The separate task source is implemented, with
focused checks. Its saved-executor preflight on frozen
`c673737c57de5dd564c8a9b3678f38bcd1e7250b` blocked with
`fresh_cluster:hidden_memory_ancestors`: membership `0::/` and mount root `/..`
expose a private cgroup view. The parent reported a visible16GiB limit with
8.15GiB used, host available16.61GiB, temporary disk8.70GiB and FD soft limit16384
with5 open, but hidden ancestor capacity remained unverifiable. No containers
were created, no restore was attempted, and the guard remains unchanged.
The eligible standard Ubuntu24.04 hosted VM passed the unchanged complete
initial-cgroup resource guard and normal one-time pulls of the exact official
image digests in the corrective run. The ordinary source remains an inactive
proposal; its immutable activation is separate from this documentation update.
Unknown globals fail closed. Production backup
provenance, actual fresh-server recovery, formal BUSINESS restore/rollback,
persistent TLS/full-stack and current Windows release remain open.

The real run used frozen implementation
[`1df303c5f864471b5d1881a930b42fe0f2d462e7`](https://github.com/justintanghx/CostFlow/commit/1df303c5f864471b5d1881a930b42fe0f2d462e7),
tree `1f13d825fae96ba5847c81d11f59a951db2b6c87`. It uses the published
[`2b9ede77` PG owner lifecycle](https://github.com/justintanghx/CostFlow/commit/2b9ede77c76ed8c859c45eb28535525fcdf16c69).
The original three sanitized receipts are archived byte-for-byte in the
[native-source archive](qualification/archive/2026-10-02-native-source-auth/README.md),
with sizes, SHA256 values and run/artifact identities in its
[index](qualification/archive/2026-10-02-native-source-auth/INDEX.json).
The [PG-only archive](qualification/archive/2026-10-02-private-postgres-source/README.md)
and [original cached-native results](rehearsal/native-auth-integration.md#recorded-execution)
retain their original successes, failures and narrower runtime identities.

Both development integration branches, `cloud/night-rehearsal-integration-20261002`
and `cloud/cloud-chain-integration-20261002`, continue checkpoint
`1c8ece24f7916b934d08a96ee61fb5d971902591` through the native implementation and
[receipt archive `99ae4b60`](https://github.com/justintanghx/CostFlow/commit/99ae4b6004c25ed56be1c25ab069a76c7c400d63),
reviewed container fixes through
[`ca10994e25528e45bbb445a90d348669904fb891`](https://github.com/justintanghx/CostFlow/commit/ca10994e25528e45bbb445a90d348669904fb891)
(tree `30cf3476d22c279d7766b6df459c879abc0cd6b8`), and both original container archives:
[failed full run `0639d123`](https://github.com/justintanghx/CostFlow/commit/0639d123260a4612c1bd55711a61c38f7265925b)
and [passing full run `66c3614f`](https://github.com/justintanghx/CostFlow/commit/66c3614f97681fc8c7d4c3a6ba858afe68414e3d).
Normal merge and documentation organization preserve both immutable archive
commits in ancestry. The three byte-identical compatibility JSON copies have one
canonical location in the earlier archive; the passing archive's existing hash
index references those bytes by relative paths. The reviewed recovery implementation `07fff1ec`, logical comparison
[`aaee1dc22fb5d2e54a3e0d96ac00e22587470b0c`](https://github.com/justintanghx/CostFlow/commit/aaee1dc22fb5d2e54a3e0d96ac00e22587470b0c)
and immutable [recovery archive `d8ab1bb7`](https://github.com/justintanghx/CostFlow/commit/d8ab1bb765b9b2af96bff4cae388acc61f174502)
are integrated as well on frozen `9ff1474ade1dc634ed23cdfdc5b63c90568cac46`.
Its container/recovery runtime code matched executed `aaee1dc`. This normal
merge integrates fresh source `c673737c` (tree
`dc1ec4788ffb88bc8611b642dcc685d36f09e1b3`) and ordinary Windows candidate
`bf40407d4289af2966c842725a19adfee19d35a8` (tree
`7d7ae120764f0fdd2ffbf106e52232b3c9e26bdb`), preserving both immutable
ancestries and both status sections. The fresh path preserves default and
same-cluster behavior. All135 historical/container/recovery/Windows archive
SHA256 and byte-count bindings remain unchanged. Earlier Windows, production-reference, restore, TLS
and business work remains in ancestry. Enabled activation commits stay on their
dedicated refs; both PG workflows retain literal false guards and empty
activation/budget pins in integration. Publishing these branches cannot activate
those jobs. No CI rerun, main, release, production or saved-environment change
is part of this integration.

The container executor's initial `1c8ece24` probe failed at
`postgres_starting/postgres:port_binding` with no realized host mapping on its
internal Docker network. Providers were not reached and cleanup passed.
`f9b2e28f` fixed transport with owned loopback relays to unpublished internal
PG/Kong endpoints. The next probe exposed Kong's Ada library hidden by the
harness vendor-root tmpfs; targeted diagnostics established that cause.
`453aa8d2` moved writable Kong state to a private prefix and passed compatibility,
then failed its first full run at the fifth check's retained default401 versus
observed403. The explicit pinned-version contract in `ca10994e` subsequently
passed the complete real protocol, including exact403/`bad_jwt`, shipping401,
no access and independent session absence. Earlier failed receipts remain failed;
all observed runs had complete owned cleanup. Wiring and limits are in the
[real-container runbook](rehearsal/REAL_AUTH_REHEARSAL.md#actual-bounded-wiring).

The native combined runtime took 196.56 seconds, including official acquisition, source
build, real checks and cleanup; PG's Make build took 142.53 seconds. The Linux job
took 276 seconds and the run 281 seconds, below the single-attempt 30-minute
ceiling. Only three text receipts were uploaded: 41,716 raw bytes, 10,587 ZIP
bytes, retained for one day. Their durable Git archive remains available after
the Actions artifact expires. No binary upload/cache or dependency cache was
used. The parent verified fresh GitHubFree included headroom and account-wide
$0 Actions Stop usage before activation. Timing API zero billable milliseconds
does not establish zero included-minute use or a settled account bill; reporting
may lag. No purchase or automatic retry occurred, and no repeat CI is needed
for this documentation integration.

### Reproducible source and offline checks

Use the canonical Python 3.13.7 hash-locked venv in a clean checkout. The
completed runtime can be bound independently to its exact published source:

```sh
git clone https://github.com/justintanghx/CostFlow.git /absolute/new-costflow-checkout
cd /absolute/new-costflow-checkout
git switch --detach 1df303c5f864471b5d1881a930b42fe0f2d462e7
python -B scripts/cloud_dev.py verify-source \
  --expected-commit 1df303c5f864471b5d1881a930b42fe0f2d462e7 \
  --expected-tree 1f13d825fae96ba5847c81d11f59a951db2b6c87 --attempt 1
python -B -m pytest -q -p no:cacheprovider \
  tests/test_native_auth_source_postgres.py tests/test_native_auth_artifacts.py \
  tests/test_native_auth_integration.py tests/test_private_postgres_source.py \
  tests/test_real_auth_rehearsal.py tests/test_real_auth_stack.py \
  tests/test_cloud_windows_acceptance.py tests/test_server_rebuild_reference.py \
  tests/test_phase9_local_dump_restore.py \
  tests/test_phase9_capture_business_restore_expected.py \
  tests/test_phase9_restore_business_verify.py \
  tests/test_phase9_application_restore_gate.py
```

The six native/source-PG files supplied 172 passing offline tests before the real
run. The earlier native integration suite above passed **498 tests in 10.69 seconds**,
including preserved Windows, inert server-reference and restore contracts.
The earlier combined container integration passed **587 tests in 13.46 seconds**
on the same focused test paths, including the added container contracts. Ruff,
syntax and original/canonical archive hash checks passed on the combined source.
The source-verification command above identifies the earlier native runtime;
container auth acceptance remains bound separately to `ca10994e`, and the later
restore/TLS acceptance to `aaee1dc`, each with its own immutable archive. The
frozen `9ff1474a` recovery integration passed **711 focused tests in19.70seconds**, covering
native/container/recovery/restore/migration/Windows contracts and explicit TLS
fixtures. The separate fresh-cluster task source passed **768 focused tests in
18.89seconds**, with Ruff, syntax, unchanged qualified-core function/ownership
contracts and all90 historical/container/recovery archive hash bindings. The two
existing JUnit record-property warnings remain visible. The final combined fresh/Windows
normal-merge source passed **1197 focused tests in25.04seconds**, with no failures
or skips, the same two JUnit warnings, Ruff and all135 archive bindings verified.
These offline checks do not build
PG, acquire artifacts or qualify a runtime. No `costflow/` product code changed, so generated product
documentation and the retained full product/release gate are not renewed here.

For a later independently authorized runtime reproduction on a standard Linux
runner with the canonical venv and system Python, use the same frozen checkout
and fresh external sibling paths. The reusable backend has its own 24-minute
ceiling and cleanup reserve:

```sh
cf_reproduction_root=$(mktemp -d /tmp/cf-npg-XXXXXX)
python -B scripts/native_auth_source_postgres.py \
  --source-commit 1df303c5f864471b5d1881a930b42fe0f2d462e7 \
  --source-tree 1f13d825fae96ba5847c81d11f59a951db2b6c87 \
  --pg-root "$cf_reproduction_root/pg" \
  --artifact-root "$cf_reproduction_root/artifacts" \
  --output "$cf_reproduction_root/result" --download-official
```

This command is documentation, not a request for another run. No sudo, system
installation, DockerHub, public ports, global trust or production input is
required. Future CI still needs fresh account headroom and the existing $0 Stop
usage guard; the consumed activation and its old billing snapshot are not
reusable execution authority. Exact artifact hashes, lifecycle/cleanup details
and the consumed activation identity are in the
[source-native runbook](rehearsal/native-source-auth-integration.md).
Use the existing [restore preparation](RESTORE_PORTABILITY_PREPARATION.md) and
[Windows acceptance preparation](CLOUD_DEVELOPMENT.md#one-frozen-signed-windows-client-acceptance--2026-10-02-disabled)
for the remaining gates rather than relabeling Linux evidence.

The dated sections below preserve earlier checkpoints and their original scope.
Their historical runtime-availability or pending-run statements do not override
the current evidence above.

## Window process census sentinel correction — 2026-10-03

[Snapshot run 37100655872](https://github.com/justintanghx/CostFlow/actions/runs/37100655872)
failed before a returned baseline at `snapshot-first / guard.scan /
snapshot.names.birth`. The receipt proves worker identity, owned reap and source
readback, but does not identify the actual PID or birth value. The historical
run's earlier generic failure also remains unattributed.

Pinned psutil 7.2.2's Windows implementation deliberately returns zero creation
time for PID 0 and for PID 4 on its documented permission fallback. The previous
uniform positive-time census predicate therefore rejected supported system
placeholders. The correction recognizes only those two Windows entries under
the pinned runtime, checks their exact system names, and gives them distinct
placeholder tokens. Ordinary processes still require finite positive birth
times; changed birth/name, denied reads, exit races and changed PID coverage
block. Every process receives fresh birth and name readbacks, including warning
processes. Fixed category and value-validity facts identify a failed predicate
without recording PID, name or time values in that diagnostic field.

The whole snapshot sentinel audit found no other source-proven compatibility
repair. Synthetic fixtures cover null shell/console/foreground/parent metadata,
COM `S_FALSE` with balanced cleanup, UIA native HWND zero without role binding,
unsupported VARIANTs, empty/negative-coordinate rectangles and cloaking values.
Existing exact role, warning, unknown-state and trust checks remain unchanged.
The corrected snapshot-only workflow remains disabled with blank source pins
until its reviewed activation candidate. It retains the existing five-minute
job and private one-day receipt; installation and release acceptance remain
unqualified.

## Window snapshot diagnostic preparation — 2026-10-03

[Historical run 37097740388](https://github.com/justintanghx/CostFlow/actions/runs/37097740388)
completed public provenance and direct observer identity checks, then failed at
`snapshot-first` before returning a baseline. It did not reach profile, DPAPI,
Setup or product launch. Its inner `RuntimeError` did not identify a predicate;
the actual native cause remains unmeasured.

The shared preinstall observer now records fixed stage/predicate IDs, bounded
checkpoint states and cleanup debt without exposing native names or exception
messages. Fresh process enumeration/name/birth readbacks reject denied reads,
PID reuse and changed coverage. Native window/monitor callbacks contain Python
exceptions; desktop/WTS/UIA/trust cleanup preserves the first failure. Root
VARIANT type/BOOL and geometry unknown states remain blocking under the original
exact role contracts. HRESULT zero on a semantic error does not indicate success.
Source Git commands use the existing three-second selfcheck cap in both modes;
the parent owns/reaps the observer, without claiming descendant Git reap.

The existing observer workflow is prepared as one disabled snapshot-only capture:
two source-bound snapshot pairs and the shared preinstall classification, with
no tracked product owner. It needs no historical asset fixture, WinApp CLI,
profile, DPAPI or product installation. It retains blank source pins, literal
`false`, a fresh creation-only attempt-1 ref, standard Windows runner, five-minute
job, one-minute capture step, fifteen-second owned worker and five-second reap.
Only a private bounded receipt is retained for one day. Offline synthetic tests
and independent source review qualify preparation. Native execution remains
pending exact candidate review, fresh zero-incremental-cost budget evidence and
explicit activation authority; no new run is implied by this preparation.

## Observer file-stamp qualification and historical continuation — 2026-10-03

[Observer-only run 37096231690](https://github.com/justintanghx/CostFlow/actions/runs/37096231690)
passed on attempt 1 at activation `16d8cca7`, source `4bb390c1`. The native
receipt and independent review confirm direct worker, handle/path stamp and hash,
parent/argv/birth checks, exit zero, owned reap and source readback. No timeout,
forced termination, window collection, DPAPI, product or install was executed.
The previous [run 37094688009](https://github.com/justintanghx/CostFlow/actions/runs/37094688009)
failed before hashing at `image.stable_before`; its exact differing field remains
unmeasured.

Pinned CPython 3.13.7 [Windows path stat](https://github.com/python/cpython/blob/v3.13.7/Modules/posixmodule.c#L2063-L2072)
copies birthtime into ctime, while [fstat](https://github.com/python/cpython/blob/v3.13.7/Python/fileutils.c#L1143-L1191)
retains ChangeTime. The qualified repair compares device/inode, size, mtime and
birthtime across handle/path snapshots, preserving same-handle ChangeTime and
all fields across hashing. Missing/malformed data, unsupported Windows runtimes
and mismatches fail closed with fixed per-field codes. Linux ctime checks and
all process/launcher/passive/security rules remain unchanged.

The next combined historical preparation inherits this exact repair and rebinds
only harness identities in the four-member public input fixture; proof and
canonical evidence bytes and every historical asset identity remain unchanged.
Both freeze and acquisition source pins must match the new source. Historical
CLI stdout now contains only fixed failure stage/type/code and boolean fields;
detailed conditions and VM process identities remain in the private one-day
receipt. Source/fixture validation and independent review qualify preparation;
no further observer-only run is needed. Combined native acceptance remains
pending reviewed exact activation pins and applicable fresh budget checks.

## Combined passive precheck and historical installation proposal — 2026-10-03

The completed [read-only hosted inventory](https://github.com/justintanghx/CostFlow/actions/runs/37089008756)
establishes native collection only, not installation or release acceptance. Its
detailed ephemeral VM evidence stays outside Git history. WS_VISIBLE alone is
not proof of displayed UI and the previously blocked baseline is not an OS
installation prohibition.

The refreshed disabled proposal performs a bounded passive precheck before synthetic
DPAPI and Setup in the same historical job, then continues only if every visible
baseline HWND has a reviewed exact role. Both guard paths use the same decision;
only tracked exact-image CostFlow HWNDs reach the product window-kind check.
Current-run HWND/TID, PID/birth/session/path/hash, verified native Microsoft leaf,
input desktop and passive root metadata are revalidated. Rules cover the actual
desktop/taskbar, nonpresent passive Explorer helpers and a stable existing runner
terminal. The documented message-only pseudoconsole exception needs its exact
console witness, same-package OpenConsole/Terminal owner and native geometry;
it does not turn general UIA failures into safe windows. Unknown or changed
baseline windows, real dialogs, security-associated windows and secure desktops
remain blocking.

Native rectangles, monitor intersection, read-only DWM cloaking and fixed root
UIA dialog/modal/focus booleans have bounded, typed unknown/error states. No
captions, values, tree walking, mouse/keyboard input, DPI-setting changes,
screenshots or trust/security changes are added. Supplementary native facts have
not run; an unresolved input layer still stops before Setup. The existing
15-second owned observer timeout (12-second internal budget, five-second reap),
18-minute job and 12-minute applied step are retained. Only the bounded receipt
may be uploaded to the private Actions artifact for one day under owner approval;
no detailed VM metadata is committed. Frozen pin review and fresh budget evidence
remain required before any activation.

The existing sequence supports ordinary silent 2.4.6 Setup, installed image/
updater/version readback and two distinct cold native login-visibility launches.
It has no exact 2.4.5 baseline or immutable current signed candidate; upgrade,
current-candidate, release, BUSINESS, interactive-flow and consumer SmartScreen
qualification remain false even if this historical diagnostic passes. No
certificate import, warning suppression, trust change or launch-policy exception
is added. Unknown/security-associated windows, real prompts and secure desktops
remain blocking. Existing provenance and DPAPI controls run in this fresh VM
before product execution; prior partial success does not authorize skipping them.

## Read-only Windows baseline inventory preparation — 2026-10-03

Historical installation activation `ed1c7afc` is held. Source `9aa6522f` has two
practical blockers: every visible baseline HWND needs a tracked product owner
before Setup starts, and a later enumeration applies the Tk/CostFlow window-kind
contract to all visible windows. These rules do not establish ordinary Windows
desktop eligibility and must not be presented as completed native acceptance.

A separate inventory source uses a **five-minute Windows job / 30-second owned
observer**, with no product assets, installation, DPAPI, product launch, login,
signing or security/trust changes. It checkpoints bounded HWND/class/owner,
PID/birth/session/local image/hash and cached native signature facts, then reads
only five numeric/boolean root UIA properties. Field values, captions, UI actions
and screenshots are excluded. Embedded Microsoft signer metadata is a candidate
identity fact; catalog-only signer identity, unsupported UIA and incomplete
observations stay unknown. No window is classified safe by this inventory.

The [14 focused contracts](qualification/windows-baseline-inventory-focused-20261003.xml)
cover receipt privacy, incomplete/unsupported metadata, real synthetic owned
timeout/reaping and stderr exclusion; Ruff/diff checks passed. Windows PowerShell,
C# compilation and native APIs have not run. The
[source review](qualification/windows-baseline-inventory-source-review-20261003.json)
binds the preparation bytes. Parent review of frozen activation pins and fresh
billing evidence remains required. Actual inventory must precede a narrow,
evidence-backed correction in both enumeration paths; security prompts, secure
desktops and genuinely unknown windows must continue to block installation.

## Historical window guard correction — 2026-10-03

An independently reviewed design corrects only the historical diagnostic's
process-presence proxy. Security-process counts remain telemetry; readable,
stable input-desktop/session and PID/birth/path/hash/HWND/TID observations are
required. Visible security-associated windows, all unknown baseline/new visible
windows (including shell/taskbar hosts), inaccessible/secure/disconnected state
and detectable identity races remain blocking. There is no generic benign shell
allowlist. Silent installation and owned splash/login visibility are separate
explicit scopes; interactive installation and full UI acceptance are unsupported.

The source proposal uses a verified direct Python base worker with isolated
stdlib and existing venv packages, preserving exact startup method and trust
evidence. A 15-second observation timeout kills/reaps only that owned worker;
cleanup has a separate five-second bound. No venv redirector is launched, no
`.pth` file is executed and no Python prefix is spoofed. Fixed error envelopes
retain causal stage/code without arbitrary child content. The final image cap
is 256 MiB, correcting the initial design's 128 MiB limit so the recorded
184 MB Setup is observable. This resource-bound correction adds no trust or
visible-window exception.

This is **offline-tested source preparation**, with independently reviewed code;
the final seven-file suite passed [**491 tests**](qualification/windows-historical-window-guard-focused-20261003.xml)
with zero failures, errors or skips, including 114 new guard contracts. Ruff and
diff checks passed. The [source review](qualification/windows-historical-window-guard-source-review-20261003.json)
binds the final runtime/test hashes and JUnit evidence; the original
[design](qualification/windows-historical-window-guard-design-20261003.json) and
[design review](qualification/windows-historical-window-guard-design-review-20261003.json)
remain immutable. No native Windows run or CI activation has occurred. The original acceptance
`Valid`/no-import gate, signature helper, workflows and all 45 historical archive
records are byte-preserved. Run 37075156076 still proves its conservative guard
decision, not an OS denial or a confirmed false positive: 55 provenance checks
completed, native SignedCms and synthetic DPAPI passed, native trust stayed false,
and Setup/product UI were not reached. Every release/BUSINESS/upgrade/interactive
qualification remains false.

The existing hosted desktop may still block because its visible baseline windows
lack a safe classification contract. Top-level polling cannot prove warning
absence in other sessions/desktops or detect every transient/same-owner HWND
recreation. Native execution, if later authorized, must retain these limits,
exact immutable source/fixture inputs, an eligible environment and unchanged OS
protections. No security process, MOTW, warning, trust store or policy is altered.

## Historical Windows harness integration — 2026-10-02

The ordinary Windows candidate retains the reviewed bounded Git preflight,
strict PE/CMS zero-padding parser, exact Python 3.13.7 venv-launcher ownership
checks, and bounded phase/error diagnostics. It descends from reviewed Windows
line `4cd9f7d3` and prepared baseline `b88a915b`; activation-only commits are
excluded. Both Windows acceptance workflows remain disabled with empty frozen
inputs. The source changes prepare a useful test harness; they do not qualify
the current product candidate or grant a new Windows execution.

Actual historical run [37075156076](https://github.com/justintanghx/CostFlow/actions/runs/37075156076)
executed source `3f42af32047dfbf724c103d889d7ff67a3505921`, tree
`b22cc1f697a5216127ee104da62a265970294a9f`. All **55 provenance checks completed**:
public certificate cryptography and native `SignedCms.CheckSignature(true)`
verified the historical 2.4.6 image, Setup and updater CMS signatures. PE-image
and timestamp binding still use the retained external byte-bound proof;
revocation was not checked. Native cache-only OS trust returned **false,
`0x800b010a`**, for all three files, and trust acceptance was not evaluated.
No trust store was changed, and no private key was used.

The same run genuinely passed synthetic **native DPAPI seed/read** in distinct
owned Windows processes, with matching canonical cache hashes, preserved
settings, SQLite integrity and one verified venv launcher hop each. It then
failed `desktop_preparation.guard.security` because `smartscreen_count` was 1.
The caller was in session 2 / WinSta0 / Default; no process-to-window evidence
establishes a visible SmartScreen warning or a false positive. **Loopback,
Setup and product UI were never executed.** At that integration checkpoint the process guard and OS
protections were unchanged. Release, BUSINESS, current-candidate, upgrade,
exact 2.4.5 baseline and consumer SmartScreen qualification all remain false.

The [45-record archive](qualification/archive/2026-10-02-windows-historical-diagnostics/INDEX.json)
preserves cancellation metadata, failed/successful partial receipts, original
artifact bytes and repair evidence from seven actual runs. Earlier failures retain
their original unknown causes; the latest SmartScreen process observation is
not attributed to them. At that checkpoint the metadata-observer proposal was
unimplemented and unexecuted; the 2026-10-03 section above records its subsequent
offline preparation. No additional CI run is planned for it. The latest executable
harness previously passed **358 focused synthetic tests**; final ordinary branch
verification passed [**375**](qualification/windows-harness-integration-20261002.xml),
including 17 bounded Git preflight cases, with
zero failures, errors or skips; Ruff and diff checks passed. These Linux tests
do not add native installation, UI, trust or upgrade coverage.

Installation and upgrade acceptance remain blocked pending an identified,
legitimately eligible Windows environment with appropriate trust inputs,
immutable current signed candidate and exact baseline artifacts, and separate
owner approval for the bounded operation. Existing signed historical bytes do
not certify the current candidate. No new CI, paid resource, security change or
redundant qualified 086 rehearsal is part of this integration handoff.

## Bounded night integration rehearsal — 2026-10-02

From published e7a82530, integrate reviewed restore acceptance 5f2359ef and
explicit Linux loopback TLS transport d2ce82de. The restore change rejects
malformed scalar metadata without weakening the existing BUSINESS gate. TLS
checks exercise verified TLS 1.2/1.3, untrusted/wrong-host/plaintext rejection,
auth rejection and unknown routes on the real offline API. A managed SIGTERM
handler now unwinds the owned fixture, removes its private test certificate
files and restores the previous signal handler; its regression executes that
actual interruption. Fixture trust is per-client only, never installed globally.

Existing cached official PG15.8 digest 2c0d9479/image f5d14bcd enabled genuine
synthetic API/worker and two-row custom dump/restore execution without pulling.
Four automatic cold-start and five exact import jobs succeeded; API and SQL
readback agreed on 69.12, with migration/security hashes unchanged. Real restored
metadata passed matching requirements and rejected missing extension, wrong
version/schema and effective-setting mismatches without changing data/metadata.
Owner/ACL flags were enabled and default fixture readback matched; nondefault
ACL, production backup and formal BUSINESS recovery remain unqualified.
Owned processes, containers, tmpfs and ports were verified absent afterward.
External receipts retain original and reviewed harness results separately.
Final focused integration checks: **266 passed, 1 Windows DPAPI skipped**;
Ruff passed. Two retained JUnit record-property warnings remain visible.

The existing cloud runbook now explains SETUP execution/test before saving and
republishing, then fresh-task as-found checks, separate from ordinary task
bootstrap or background repository refresh. Publishing development code does
not change the owner's prepared e7a82530 environment snapshot or Start skill.
No environment settings/pin, main, PR, Actions, production, global trust,
credential, server or paid-service changes are part of this integration.

## Approved environment refresh integration — 2026-10-02

The approved bootstrap `8748dd6e`, staging/Windows `889742dd`, and restore
portability `cd2b0d97` candidates are integrated from published 2c without changing
Python, dependency locks, optional SDK isolation, workflows or archived evidence.
These are preparation changes; no staging, Windows installation, restore or
production acceptance is asserted. The bootstrap section below and its checked-in
settings retain their historical 2c preparation identity. After freezing this
integrated source commit/tree, the active environment helper and settings are
derived outside the repository with those exact identities and separately
SHA-256-bound bytes. They are the coordinated activation specification, avoiding
a commit that attempts to contain its own SHA. Every fresh environment must stage
and hash-verify that exact helper before use; old checkout fallback is refused.
Local validation/review/publication receipts remain outside the source checkout.
Environment settings are updated by the coordinating task; this integration does
not alter secrets, network/owner settings, servers, main, PRs or Actions.

## Bootstrap repin and migration candidate — 2026-10-02

**Historical review candidate.** The linked 2c settings remain unchanged and
`owner_review_only_not_installed`. Current bootstrap/helper/Install/Start and
saved environment identities are separately bound in the
[current handoff](CLOUD_DEVELOPMENT_HANDOFF.md#current-cloud-entry-20261009);
later publication or task initialization does not change what this candidate
had proved at this checkpoint.

Local-only branch `cloud/bootstrap-repin-candidate-20261002` starts from
published `2c56322e67256647ccafb540c9e614921fdba4b3`, tree
`cc3b9b1dcf2fbe2cf9c9df61159754c96d8e9130`. The actual published environment
has not been edited: `/workspace/CostFlow-Recovery-task` still contains clean
`a32b1b99c91da55323f38f2711ade2e0c3400616` on the foundation branch. Neither
that directory nor base `/workspace/CostFlow` is the new prepared source.
Python 3.13.7, both application hash locks, their manifest and `cloud_dev.py`
are byte-identical across those checkpoints; no dependency refresh is needed.

[Historical 2c review settings](cloud_environment_installation_settings.candidate.json) pin
the application source to the published 2c commit/tree, with a new directory
`/workspace/CostFlow-Recovery-task-2c56322e`, an exact detached checkout, and
existing `/workspace/CostFlow-Recovery-venv/bin/python`. The branch name is only
a discovery hint; an advanced branch cannot change the selected commit. The
candidate retains the existing approved Python provisioning step. Its JSON is
an exact platform-neutral installation specification for owner review, not
an applied environment configuration or a new environment.

`scripts/cloud_environment_bootstrap.py` is a standalone installer/preflight
candidate, plan by default. These new helper bytes are intentionally **not**
present at the older pinned 2c commit. The later publisher must stage the exact
SHA-256-bound reviewed helper at `/workspace/CostFlow-Recovery-bootstrap.py`
outside the source checkout, using the approved installation delivery mechanism;
do not fetch it from mutable base main or imply 2c contains it. The settings
specify the existing bootstrap interpreter and exact installation/pre-task argv.
No credential value, token argument, DSN or secret file is part of either file.

Preparation clones only the fixed repository, selects the immutable commit and
checks its exact tree, clean root, all dependency inputs/hash locks and required
published helpers. Existing directories are verified rather than reset,
deleted or overwritten; failures retain partial state with sanitized stage/code.
The application venv must have Python 3.13.7, its exact prefix, all active locked
distribution versions, successful pip check and neither optional Tencent SDK
distribution. Existing compatible dependencies are reused. Only explicit
`--allow-locked-install` permits the unchanged hash-locked `cloud_dev.py setup`
on a missing venv; no repair of an incompatible existing venv is permitted.
The optional SDK remains a separately approved venv and lock, never an
application bootstrap dependency.

After later owner-approved environment publication, start a fresh task at the
new workspace directory and run the settings' pre-task `verify` command before
edits. It requires actual cwd equal to the pinned checkout as well as its exact
source identity, so pointing at the latest directory from an old a32b/base-main
cwd cannot yield a task-start pass. Record that source receipt before creating
new task work. Preserve old running tasks/directories; do not migrate them in
place. The helper's default plan and verification do not clone/install or
publish settings. Installation authority is separate from this code candidate.

Focused checks: **45 passed, 1 Windows DPAPI skipped**, plus Ruff. A fresh
local-only clone at `/workspace/CostFlow-bootstrap-repin-validation-v_yocdy7/checkout`
passed prepare and actual-cwd verify at exact 2c commit/tree, detached and clean,
using the existing Python 3.13.7 application venv. All 113 active locked entries
matched, pip check and the pinned existing `cloud_dev.py doctor` passed, and no
dependency installation occurred. Actual old-a32 source and old-cwd refusals
returned `SourceCommitMismatch` and `TaskCwdMismatch` before runtime.
The initial review found an empty managed `.git` marker false positive and
missing stage-local errors; both were repaired with focused regression checks.
This validates local checkout preparation and cached runtime portability, not
remote access, fresh dependency download, environment publication or cloud
operational qualification. Final independent review is recorded in the external
validation receipt; staging and hash verification of the reviewed helper remain
mandatory provisioning prerequisites in each later fresh environment. No environment settings, credentials, server,
production data, CI, push, resource, dependency installation or operational
acceptance is part of the current local preparation.

## Reviewed Tencent tools consolidation — 2026-10-02

Local branch `cloud/tencent-tools-integration-20261002` starts from clean
`e8035eee58a44ac14e43370f3bc6e10fedf0d7d0`, tree
`a55fee3fc46b76ff0018f81930c2d3ddb775a923`. Normal Git fetch verified and
conflict-free merges retained both published source histories:

- `cloud/tencent-readonly-client-20261002`:
  `2410557bb27cd8c830d3c649872dc1201875e7a0`, tree
  `0cc0dfbf5a5512edca964a37d7bcbdb36846b849`.
- `cloud/host-inventory-20261002`:
  `10b02df9fc96b8a34aebf5eb3cfa7ea85eb9680d`, tree
  `752aa41dd9507c69abca0c270c8960fe7bfb74e0`.

The truncated encoded patch was not used. The Windows continuation, staging
cold-start initializer and all 62 archived records remain byte-identical to
the starting checkout. Both standalone tools and their focused documentation
are now included. No shared application/business behavior, application lock,
workflow, production setting or credential was changed.

The [dedicated client](TENCENT_READONLY_CLIENT.md) defaults to a credential-free,
network-free plan. Its only live-query scope is the three fixed Describe actions
for `lhins-aj1j9uqu`, `ap-shanghai`, at the verified HTTPS Lighthouse endpoint;
there are no action/target/endpoint overrides. Transport scope, redirect/TLS,
pagination, fail-stop and sanitizer guards remain intact. Its separate complete
seven-distribution optional hash lock is preserved. Source-task evidence reports
the clean Python 3.13.7 locked installation, 25 SDK/mocked contracts, pip check
and wrong-hash rejection passed; none of those installation checks was repeated
in this consolidation, where the optional SDK is absent.

Parent-provided connection context records an earlier successful observation
at **10:37**, with three actual permitted read API calls. This is separate
historical live evidence, not a new run of the integrated client. The current
integration uses only dummy data and mock transport and neither reads Tencent
credentials nor calls Tencent. It does not renew authentication, prove exclusive
effective permissions, complete host coverage, public reachability or billing.

The [fixed host inventory candidate](READ_ONLY_HOST_INVENTORY.md) is now included
from its verified branch; the earlier failed cross-task executor start did not
integrate or execute it. This consolidation also does not execute it. Privileged
TAT command creation/grants, bootstrap/root-owned deployment files, launcher
startup and output semantics, owner hash approvals, actual host identity and
Ubuntu/Python/Docker/socket prerequisites remain separately unverified and
unapproved. No DB, deployment, SSH, sudoers or general Docker authority is
granted by this code or by the earlier read-only API success.

The only integration code adjustment is test-only: synthetic JSON request
fixtures let core client contracts run without the optional SDK, three actual
SDK/signing/redirect/proxy cases explicitly skip, and missing SDK is verified
to fail before credential access. Eight focused files spanning both tools and
the preserved cold-start/Windows contracts passed: **273 tests and 48 subtests;
17 skipped, 0 failures/errors**. The skips are exactly three absent optional
SDK cases and fourteen Windows-only cases. Ruff/format, in-memory compile,
client dry-run, invalid-argument sanitization and diff checks passed. No full
A/B/C, performance, PostgreSQL runtime or native Windows gate was run.
Independent read-only frozen-source and receipt review found no blocker and
confirmed the preserved implementation bytes and bounded offline claims. The
reviewer ran no tests, network, Docker or host commands.

Owner approval allows only a normal fast-forward of the existing
`cloud/cloud-chain-integration-20261002` from
`18a0548798c8032f046445fe2f2a599852e32d90`, after review and rechecking remote
identity and workflow triggers. No existing workflow push filter matches that
target; workflow bytes are unchanged. A read-only live Actions inventory lookup
returned `Forbidden`, so no live run-count readback is claimed through that
route and no bypass was attempted. No force, main merge, PR, dispatch, host
execution or security change is authorized. Exact tested/published identities,
focused JUnit, preservation checks and the portable patch are recorded outside
the checkout in `/workspace/tencent-remote-integration-8iu_5469/`. Incremental
spending is zero. Earlier failures and acceptance boundaries below remain
preserved rather than replaced by the mock results.

## Automatic synthetic cold-start prerequisite — 2026-10-02

Local branch `cloud/synthetic-cold-start-20261002` starts from preserved
integration `387150c5d915380859e4a4a7ab4e07b8c00314e0`. The three earlier
red attempts below remain evidence: worker-first lacked a FLOW output;
source-first lacked a contract-rollup revision while active jobs deferred
bootstrap; explicitly queued bootstrap succeeded but the synthetic project
profile hid the API row (`computed_api_publication_mismatch`). These are missing
synthetic fixture initialization, ordering and display data. The controlled
lane generates its own operator configuration; missing configuration and
schema are negative controls, not unresolved operator facts. They must still
fail closed. No shared production-code defect is established by these failures,
and no production behavior was changed. No deployment identity or backup fact
is inferred from these synthetic failures.

The retained staging driver (`scripts/cloud_workload.py`) already initializes
an empty FLOW projection through the shipping `rebuild_flow_projection` before
starting the real worker; `.devcontainer/perf/foundation.json` records this
prerequisite. The tiny staging helper now applies that same order automatically
instead of manually queuing bootstrap jobs. It checks the clean reviewed
commit/tree, cached image, owned loopback endpoint, least-privileged role,
database owner/version, exact 119-table business inventory plus ledger,
74 source-pinned migrations, and empty source/output/job/revision state first.
It requires the actual builder's persisted zero-row output, then starts the
shipping worker before import. Four automatically queued jobs must have real
successful outputs and completion timestamps. A complete authenticated
`cost_summary:1` readback must display zero synthetic dynamic cost with no
source rows. Only then are the two-row import and five-job publication checked.
No snapshot/status fabrication, manual queue, readiness override, shared
API/business behavior change or permission relaxation is introduced.

The supported invocation is dry-run by default. Execution requires reviewed
source identities and a new evidence directory outside the checkout:

```sh
python -B scripts/phase9_synthetic_api_rehearsal.py --execute \
  --expected-commit <reviewed-40-hex-commit> \
  --expected-tree <reviewed-40-hex-tree> \
  --output /tmp/costflow-automatic-cold-start-new
```

On the same fresh instance, missing configuration and genuinely absent schema
are rejected before seeding, with an independent read-only check that the
negative initialization created no public tables. The normal tracked fixture
and migrations then initialize the schema. Existing resource, ownership,
runtime-role denial and protected-state/cleanup guards remain required.
Frozen code `46b95d69bf9cb01bdcb668a8959036e8e502606e`, tree
`23c54483a3ef5dd01554dab7e89aa804051a9423`, passed exactly one fresh owned
instance. The actual working directory was
`/workspace/CostFlow-github-restore-20261002-9ebep4h9/source`, using existing
`/workspace/CostFlow-Recovery-venv/bin/python` 3.13.7; `pip check` found no broken
requirements and `cloud_dev doctor` reported clean source and matching Python.
API `http://127.0.0.1:60601` and database
`127.0.0.1:32778/costflow_shadow` used the existing pinned cached official
PG15.8 image, with no pull. Missing-configuration/schema controls passed on the
same empty instance. The shipping initializer persisted FLOW revision 1 with
zero rows, then the real worker automatically completed all four bootstrap jobs
before source import. Complete `cost_summary:1` displayed zero dynamic cost.
No manual job queue call occurred. `/health` and `/ready` remained truthful:
`ok=true`, `configured=false` because Supabase is intentionally absent in this
synthetic bearer-auth lane; readiness evidence also requires genuine persisted
worker outputs and the authenticated complete computed readback.

The subsequent real HTTP two-row import, identical replay/result and source
revision 0→1 passed. Its five exact worker jobs succeeded with completed
persisted outputs: FLOW revision 2 bound both leaves to the import batch, project
revision 2 bound its actual job, and SQL/API `cost_summary:2` agreed on `69.12`.
The source snapshot remained unchanged after worker completion. The full
74-entry ledger and ownership/ACL/RLS/policy/role state stayed identical;
runtime ledger access remained denied with SQLSTATE 42501. Actual worker exit
was 0. Separate read-only checks confirmed both owned processes, the exact
container and tmpfs data absent, both listeners closed, prior branch pointers
unchanged, and all 62 archived lengths/SHA256 values matching their index.

Focused contracts: **71 passed, 0 failures/errors/skips**; Ruff, dry-run and
diff checks passed. Independent frozen-byte and recorded-runtime review found
no blocker, checked the real terminal/readback receipts and all 62 archived
hashes, and performed no edits, tests, Docker or network actions. The final
handoff update is documentation-only after the verified code. Evidence is outside
the checkout in the existing integration
directory under `automatic-cold-start/`: `preflight.json`, focused JUnit in its
parent directory, `empty-instance-46b95d69/` with actual jobs/API/SQL/result/logs,
and `functional-and-cleanup-review.json`. Earlier red receipts remain intact.

Automatic fresh **test/staging orchestration is passed** for this one bounded
run with its documented shipping-builder prerequisite. Raw worker-only startup
without that initialization, persistent TLS staging, production/deployment
identity and backup provenance, full A/B/C/performance, real Windows/signing,
and release acceptance remain separate gates. No dependency installation,
registry/public-network access, CI, push, deployment, production access,
settings/secrets change or incremental spending occurred. The historical
integration section below describes its earlier explicit-queue candidate;
this section supersedes only that candidate's automatic staging startup gap.

## Windows continuation and tiny API/worker integration — 2026-10-02

Local branch `cloud/windows-worker-integration-20261002` continues clean published
`18a0548798c8032f046445fe2f2a599852e32d90` (tree
`8bcc1465f0c842dcb4183ab3b0793fc2883a2cff`). The separate Windows continuation's
`b2b61cb1a8444ce9dddf0b75c5e99f76651a7a3e` format patch was decoded as data:
21,394 original bytes, SHA256
`074369a2728ec053a8707ff9d0c5ca6e2b326954c2ed38e4456aeaae886ae626`;
6,238 compressed bytes, SHA256
`5bed551cfcbaf3f5794c4d08f6bd03ef8cc436d37cf472595719ec59d6fc6fd2`.
All three full-index base/result blobs matched, and normal application was
conflict-free. The local applied commit is
`1a315bdd1ddb6db809d5bc1dde09dbaa438d2807`.

Interactive Full Setup observation is opt-in on the current isolated host entry.
Exact manual approval, identity/signature guards, absent install root and
interactive Windows-session requirements remain enforced. Native installer
cancel/failure/timeout results remain failed observations; they do not qualify
GUI/UAC, upgrade, uninstall or rollback. No real Windows/signing execution has
occurred here.

The supported tiny synthetic entry is now
`scripts/phase9_synthetic_api_rehearsal.py`, dry-run by default:

```sh
python -B scripts/phase9_synthetic_api_rehearsal.py
python -B scripts/phase9_synthetic_api_rehearsal.py --execute \
  --expected-commit <reviewed-40-hex-commit> \
  --expected-tree <reviewed-40-hex-tree> \
  --output /tmp/costflow-tiny-api-worker-new
```

It reuses only the existing locked dependencies, tracked synthetic baseline
declarations and the exact cached official PG15.8 image/config identity used by
the 086 rehearsal below (`--pull=never`). One loopback database uses 1 CPU,
768 MiB and 512 MiB tmpfs. One API and one actual shipping worker each have a
single CPU affinity, CPU-time limit and ownership-checked RSS guard; PostgreSQL
pools and request/worker concurrency are bounded. Execution has a 300-second
deadline, followed by bounded cleanup. No external DSN/credentials are accepted.

The API factory injects an explicit synthetic bearer actor while retaining real
PostgreSQL session/account-security/repository/read-model components. Every API
and worker connection uses `costflow_business`; its intentional admin-ledger
denial (SQLSTATE 42501) is required. Only the fresh instance's generated admin
connection inspects the ledger/ownership/ACL/RLS/policy/role state, read-only
after initialization. No extra grants or security-setting changes are made.

The shipping worker's existing bootstrap queue function first queues its normal
cold-start jobs through the runtime role; it inserts no projection outputs.
Two invented source rows then follow HTTP inventory/import, idempotency/result,
revision and source snapshot readback before the real worker starts. All
bootstrap outputs also come from that worker. The five exact import job IDs must reach
persisted success with positive output revisions and no worker errors. The
helper checks the published project revision through SQL and the cost-summary
API, unchanged source snapshot after completion, and unchanged protected
database state. Cleanup independently verifies the worker/API process identities,
container name/id/image/run/fixture ownership, process/container absence and
closed listeners. Evidence goes to a fresh directory outside the checkout.

The first candidate's worker-before-import attempt failed on the empty synthetic
fixture: its project bootstrap reported `flow projection output is unavailable`.
Three other bootstrap jobs succeeded. All owned resources were cleaned up and
the failed receipt/logs remain outside the checkout. The tiny functional lane
now imports source rows first, so the real queued flow job can supply subsequent
publication inputs. Empty-source cold-start qualification is not claimed, and
no product behavior or output receipt was changed to bypass that failure.
The subsequent source-first attempt completed four of the five import jobs but
project publication failed with `flow projection revision is unavailable`:
the empty fixture's contract-rollup revision was absent while active foundational
jobs deferred bootstrap. Its real worker error and complete cleanup remain
retained. The setup now queues the unchanged shipping bootstrap plan before
import, allowing actual contract and flow jobs to establish the prerequisites.
No synthetic success/output rows, new grants or product changes are introduced.
That initialized attempt reached success for all nine genuine jobs (four
bootstrap and five import), but its cost-summary assertion failed because the
bare project fixture's default presentation was hidden. The final fixture makes
the invented project's ordinary profile explicitly display-eligible. This is
test data, not a bypass of the existing publication/display rule. The earlier
worker success and API view failure remain separately retained.

Frozen code commit `c40940c7a067badd962ab99cd5b2685949a58b59` (tree
`5441589b55a59c8d16b81ffc65eadb98ccdf393e`) passed the tracked entry on the real
cached PostgreSQL 150008 server. API `http://127.0.0.1:40031` and database
`127.0.0.1:32777/costflow_shadow` used the least-privileged runtime role. Both
invented rows (`12.34`, `56.78`) persisted, source revision advanced 0→1, and
idempotent replay/result/API/independent SQL readbacks agreed. All nine actual
jobs succeeded: four normally queued bootstrap jobs and the five exact source
import jobs. The import's flow output revision 1 covered both exact leaves and
its batch; its project job published revision 2. Cost-summary API
`cost_summary:2` displayed the expected `69.12`, matching persisted financial
values. The source snapshot stayed byte-semantically equal after completion.

Admin-only readbacks matched across the complete 74-entry migration ledger and
table/schema/function/database ownership/ACL, RLS, policies and role flags.
Runtime ledger access remained denied with SQLSTATE 42501. The actual worker
exited 0; owned API/worker processes, exact container, tmpfs data and both
listeners were removed. Separate read-only checks verified process/container
absence and closed ports for all four attempts, and all 62 archive lengths and
SHA256 values still match their immutable index. Prior branches remain unchanged.

Final focused combined contracts: **168 passed, 14 Windows-only skipped,
0 failures/errors/deselections**; touched Python Ruff, dry-run and diff checks
pass. Independent read-only review rechecked the frozen code and recorded real
receipts, found no blocking issue, and confirmed the explicit initialization
scope. The reviewer ran no tests, Docker or network actions. This final handoff
change is documentation-only after those reviewed/tested/runtime-verified bytes.
There are no shared API/product-code changes and no generated product-doc churn.

Evidence remains in the existing external integration evidence directory under
`windows-worker-continuation/`: exact patch/blob verification, focused JUnit,
the three red worker attempts, `worker-functional-display-eligible/` (actual
result, job states, SQL/API outputs and sanitized logs), and
`functional-and-cleanup-review.json`. Earlier failed/API-only receipts remain
retained and are not replaced by this success.

This demonstrates explicit bootstrap initialization and one tiny functional
chain. Automatic empty/fresh cold-start still has the observed prerequisite
failures above and is not qualified by this run. Persistent TLS staging, formal
BUSINESS/restore provenance, full A/B/C/performance, real Windows/signing and
release operations remain separate gates. No registry access, install, CI,
push, deployment, production access or incremental spending occurred.

## Reproducible synthetic 086 migration rehearsal — 2026-10-02

The earlier real SQL smoke passed at integration commit
`ed67a56e67f64c86d9da6670fe2c83b473aa7b16`, after correcting the temporary
orchestration's admin-role mismatch and incomplete baseline seed. Its source
was not independently portable: an untracked runner read two legacy table
declarations from local Git history. Both failures and the successful evidence
remain separately retained outside the repository.

The supported entry is now `scripts/phase9_synthetic_migration_rehearsal.py`.
It defaults to dry-run and uses only tracked source/fixture declarations plus
the existing locked dependencies. The two exact legacy declarations are
explicitly tracked in `tests/fixtures/synthetic_migration_086_legacy.sql`, with
their original source commit/hash. These are empty synthetic baseline tables;
they do not restore production data/ACLs, recreate an absent legacy oracle tag,
or replace/relax the formal BUSINESS or historical restore oracle.

From a clean Linux checkout, using the existing pinned Python environment:

```sh
python -B scripts/phase9_synthetic_migration_rehearsal.py
python -B scripts/phase9_synthetic_migration_rehearsal.py --execute --output /tmp/costflow-synthetic-086-new
```

Execution requires this exact cached official Linux/amd64 image; it never pulls
or installs anything:
`registry-1.docker.io/library/postgres@sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb`.
The image config digest must also match, and the live server must report 150008.
The existing helper initializes `supabase_admin` with an ephemeral password;
the retained seed fixture accepts that separate admin role. Credentials remain
inside the owned test process/container and its short-lived private env file.
There is no credential retrieval, alternate authentication or production DSN.

The runtime creates one owned loopback-only container and uniquely named
synthetic staging database, with 1 CPU, 768 MiB memory, 512 MiB tmpfs and a
300-second execution deadline (bounded cleanup follows). It reuses the actual
current-snapshot guard/child, full checksum-bound 013–086 ledger and exact
078/086 SQL. Both applications must execute exactly 086, savepoint rollback
must return the predecessor, and outer rollback must restore the original
schema/constraint identities, full ledger timestamps, table data, policies,
roles/accounts/MFA and table/schema/function/database owner/ACL identities.
Independent repeatable-read before/after snapshots must also match exactly.

Negative controls reject missing target approval, changed expected-manifest
hash, alternate routing, actual 086 ledger checksum corruption, and four invalid
digest values. Cleanup rechecks exact container name/id/image/run/fixture
ownership before removal; daemon failures cannot count as verified absence.
Evidence is written only to a new directory outside the checkout, and existing
outputs are refused. Source/preflight/runtime/cleanup failures remain red.

Focused contracts pass **110 tests**, with Ruff, dry-run and diff checks passing.
The pre-freeze read-only review identified termination handling, wrong-cwd
seeding and JSON redaction defects; all three have repairs and focused failure
contracts. The reviewer rechecked frozen commit
`9a2a54da7f0d67a59134920262f26fc7bc99d53a` (tree
`a3bc037de67aceb8d0fecfc2666446c05297d68f`), confirmed all three resolved and
found no remaining blocking findings. The reviewer ran no tests or Docker.

One clean local **depth-one, no-tags checkout** of that exact commit reproduced
the supported entry successfully: exit 0 on actual PostgreSQL 150008, both
non-noop apply lists exactly `["086"]`, savepoint rollback/reapply and outer
rollback verified. The historical fixture-source commit was absent from this
clone. `PYTHONPATH` was unset for the run; the checkout and all source inputs
were clean. Existing Python/dependencies and the cached image were reused;
there was no setup, dependency install, image pull or hidden history lookup.

Independent before/after snapshots matched exactly across all119 table
identities and12 tiny synthetic business rows, the74-entry 013–086 ledger
including original timestamps,116 policies,835 permission probes, roles,
synthetic account/MFA identities and table/schema/function/database ownership
and ACL facts. All five negative-control groups passed, including the four
invalid digest values. The owned container and tmpfs data were removed, and a
separate successful Docker listing verified absence. All62 archival record
lengths/hashes still match the immutable index. Original orchestration failures
remain retained rather than replaced by this success.

Evidence remains outside the checkout in the existing integration evidence
directory: `reproducible-synthetic086-clean-checkout.json`,
`reproducible-synthetic086-clean-smoke-9a2a54da/` (result, actual child receipt,
before/after and negative-control records),
`reproducible-synthetic086-reviewed-focused.xml`, and
`reproducible-synthetic086-result.json`. The final handoff update changes only
documentation after the reviewed/tested source commit; it requires no repeated
real smoke. No remote push was made, and incremental monetary spending was zero.

This section supersedes the older runtime-availability inventory below; those
records describe their own earlier checkpoint. No formal application restore,
production backup recovery, historical 013–085 rollback, Windows, performance,
CI or release acceptance is claimed by this small synthetic SQL rehearsal.

## Local integration of restore and Windows signer guards — 2026-10-02

Integration branch `cloud/cloud-chain-integration-20261002` starts from restore
commit `b6aeab4f2469a904ec95182a8f458157782033a1`. The separate Windows stream's
`0b51140a0c7fc5849da06f764bf74b60f49ded7b` format patch was reconstructed as exact
LF bytes: 11,828 bytes, SHA256
`5911117ba1d426181f1b4b16b524d5f036fdbeb1ccb1f5432130b47a3c75be8a`.
All three full-index base and resulting blob identities matched. It applied
normally without conflicts; archival and original continuation branches remain
unchanged. No GitHub write was made.

The Windows changes require Valid Authenticode and continuity with the selected
existing signer for the embedded preceding full-package executable before
packaging starts, and for baseline Setup/application at the shipping upgrade
boundary. Stored canary receipts enforce the same signer. Certificate rotation
is not implicit acceptance. The PowerShell checks themselves were not executed
on Windows, and no current certificate/private key, real signing, packaging,
installation, GUI, UAC, upgrade, uninstall or rollback result was produced here.

Combined directly affected Linux contracts: **357 passed, 19 skipped,
2 deselected**. The scope is capture/business/application/local restore and
BUSINESS evidence binding, plus release canary/feed/tail/finalize consumers.
Thirteen skips require Windows PowerShell transport/parser or native process
cleanup; six feed guard skips require PowerShell. The two deselected canary
session-lifecycle cases encounter the retained Linux platform guard before their
mocked Windows launcher logic. Their test ASTs and WindowsSandboxRunner class
are byte-semantically unchanged from the archival baseline; they remain Windows
coverage gaps, not passing or waived safety guards.

An initial expanded audit additionally ran `test_release_222_contract.py` and
recorded **415 passed, 16 skipped, 2 deselected, 1 failure**. The failure is
`test_quality_lane_contract_is_shared_by_local_and_ci`: its old expected marker
strings omit the existing `and not performance_experiment` exclusion. Both the
test and actual lane-definition file are unchanged from archive. Preserve this
baseline discrepancy; no lane assertion, marker or full A/B/C gate was weakened.
That broader legacy lane assertion is outside the final directly affected set.

Touched Python Ruff/syntax and JSON checks pass. All 62 archival record hashes
and lengths remain unchanged. Only local mocked/static tooling evidence exists;
there was no real PG/restore, Windows execution, CI, image pull/build, signing,
production operation, resource creation, environment deletion or incremental
spending. The Windows-only stream review was not a review of restore code.
The independent read-only review of both streams at
`ad43207aeb582c77c8b473cad311ff08536986d2` found one **blocking restore issue**:
a restored current database with the complete 013–086 migration ledger makes
the retained migration runner skip all migrations and fail with
`first_apply_noop`. The adapter's passing fixtures had supplied a successful
migration receipt, so they did not establish this composition. No blocking
finding was identified in the Windows signer changes; real Windows execution
remains unverified.

A focused contract at that checkpoint composed the current application gate with the real
migration child and real migration-apply logic against a mocked complete current
ledger. It confirms `ready=false`, `first_apply_noop`, no rollback/reapply success
and no change to the restored ledger/schema. The application/migration focused
set passed **33 contracts**. It preserved the safeguard and demonstrated the
blocked composition. The explicit rehearsal implementation below addresses
that tooling P1; this historical review result is retained, not overwritten.

### Explicit current-snapshot rehearsal — local qualification only

Current 2.4.6 application restore now requires the explicit argument
`--migration-rehearsal current-snapshot-086`. The staging verifier binds that
exact argument before any external call. The application gate passes an
explicit mode, the exact approved disposable database and pinned expected-data
manifest path/SHA256 to the real migration child. Missing authorization is red
before children run. Historical 2.2.2 retains its original first-apply semantics,
including rejecting a fully applied ledger with `first_apply_noop`.

This mode separates complete current-snapshot integrity from a **086-only**
migration rehearsal. It validates the complete checksum-bound 013–086 ledger,
current expected table/data/security facts, exact 078/086 SQL bytes and actual
086 CHECK expression on PostgreSQL 15.8 before preparation. The standalone
child enforces loopback, the exact `costflow_staging_` target/approval and rejects
alternate libpq routing. A staging name alone does not prove infrastructure
isolation; reviewed runtime and backup identity remain external prerequisites.

Inside one outer transaction, the child holds migration and table locks, adds
and validates the retained 078 predecessor CHECK before removing the equivalent
086 CHECK, and temporarily removes only the 086 ledger entry. The real migration
apply logic executes 086 in a savepoint, which is forcibly rolled back; the
predecessor data/schema/ledger contract must return exactly. A second real 086
apply must reproduce the first applied contract and complete ledger. A no-op or
unequal rollback/reapply contract remains red.

The successful outer rehearsal is also deliberately rolled back. Full original
ledger identity, including `applied_at`, and initial/final data, schema and
security hashes must match before a successful child receipt is emitted.
Failure anywhere rolls back the outer transaction; readback failure is red.
The distinct `costflow.current_snapshot_migration_rehearsal.v1` receipt labels
its executed migration coverage as 086 only and separately
records full current-snapshot integrity. It does not claim historical 013–085
rollback coverage or restore/disaster-recovery qualification. The application
gate rejects absent, unexecuted, wrong-mode or forged no-op proof; the outer
restore requires the current rehearsal marker in its exact application receipt.
Historical application and acceptance validators reject this receipt type and
its current-mode fields even if its type is relabeled to the old generic type.
The composed contract passes the actual current child receipt through both
historical validators to verify that boundary.

Only mocked SQL transports and source-bound command composition are qualified
here. No real PG, restore, runtime, Windows, CI, install, signing, production,
push, performance or paid operation was performed. Real execution remains
required before operational readiness; unit fixtures are not acceptance evidence.
Final focused qualification: **228 passed, no failures, skips or deselections**,
covering all six restore/BUSINESS contract files and the 14 directly affected
historical restore-acceptance cases. Ruff, AST syntax and diff checks pass.
The independent read-only reviewer rechecked
`2a12d120ed705b1a7eec40e7a62f953d0e1b38ec`
(tree `ba1dc081c06c9fdc397177797b43d304d13e5cfb`) and found P1 and P2 resolved
within this bounded tooling scope, with no remaining blocking findings.
This final handoff update changes documentation only after that code review;
no real execution or operational acceptance is inferred.

An expanded
acceptance-file audit separately recorded 88 passing and five failing unchanged
staging/query-plan fixture assertions. The test file is byte-identical to the
baseline, and the acceptance module AST is unchanged except the new current-mode
rejection. Those broader discrepancies are retained without weakening or waiving
them at that checkpoint; no real performance workload was executed. The bounded
availability/fixture follow-up below supplies actual baseline replay and repairs
the two fixture causes without changing validator requirements.

### Existing runtime availability and five-failure triage

Read-only inventory in this executor found Docker 28.4.0 reachable through the
local `unix:///var/run/docker.sock`, but **zero local images and zero existing
containers**. `postgres`, `initdb`, `pg_ctl` and `psql` were absent from PATH and
the checked `/usr/bin`, `/usr/lib`, `/usr/local`, `/opt`, `/workspace` and `/tmp`
locations. Therefore no existing PostgreSQL 15.8 runtime was available. No image
was downloaded, dependency installed, database/container/service created or real
migration smoke executed. Runtime cleanup was not needed. The full real restore
chain remains unqualified; the 086 rehearsal still has mocked qualification only.

A fresh local, dependency-reusing copy of pre-rehearsal checkpoint
`ac2706989d4aff6f0d0311ae0564a40fa373d5d7` reproduced the ordinary terminal,
CLI and provider-count failures exactly. JSON-only baseline collector replay
of the amber-ratio and split-identity variants reproduced their terminal red
result; those two complete performance-named tests were not rerun. No performance
workload or timing measurement was executed. The five retained IDs/errors are:

| Test ID in `tests/test_phase9_acceptance_evidence.py` | Retained error | Baseline cause |
| --- | --- | --- |
| `test_staging_terminal_evidence_accepts_only_complete_bound_hard_gates` | `ready=False`, expected `True` | Fixture catalog 013–043/count31 rejected by retained 013–086/count74 validator |
| `test_cli_writes_machine_readable_staging_terminal_verdict` | exit2, expected0 | Same fixture; `migration rollback/reapply proof is incomplete` |
| `test_staging_performance_reports_amber_exact_ratio_without_rounding` | terminal `ready=False`, expected `True` | Same restore fixture; the retained metric assertions had already passed |
| `test_staging_performance_binds_runtime_derived_split_count_and_hash` | `ready=False`, expected `True` | Same restore fixture; baseline JSON-only variant replay confirms it |
| `test_query_plan_sampler_executes_exact_14_read_paths_and_sql_categories` | provider calls13, expected14 | Commit `7f6c0ff76fa8aaeff7851f390cf7c83219a7225f` retired `worker_roster`, leaving13 provider paths; the old test was stale |

The synthetic restore fixture now derives the exact migration catalog/hash from
the retained repository discovery. The renamed provider test explicitly checks
all13 current provider keys exactly once, keeping all three SQL-category and
read-only assertions. No provider, production behavior, validation guard or
BUSINESS provenance was changed. All three offline fixture variants now pass
terminal validation within their clearly synthetic JSON-only scope; this is not
real application-gate or restore evidence.

Final focused check: **231 passed, no failures/skips/deselections**, covering the
six restore/BUSINESS contract files and17 ordinary/restore/provider acceptance
cases. Ruff, syntax and diff checks pass. The original clean integration
checkpoint remains in branch history; archival and original stream refs/bytes
remain unchanged. Evidence is organized under the existing integration evidence
directory, including runtime availability, baseline checkout/replay, exact
retained failures, repaired offline variants and final JUnit/log results.

## Isolated restore binding implementation — 2026-10-02

The continuation starts from archival commit
`ad9d11d8d3a44c725fe507d7f70c075fdd7a776a`, on a separate local
`cloud/staging-restore-preflight-20261002` branch. The archive retains its code,
note and exactly 62 approved validation records. Other historical/intermediate
records, raw profiler/workload outputs and environment retention remain separate
review items. No archival bytes or product files are changed.

Concrete gap: the retained `phase9_local_dump_restore.py` verified dump hashes,
immutable images, owned loopback containers and application/migration readback,
but did not require backup-source provenance or a reviewed staging identity.
Its new opt-in `--environment staging --staging-manifest <private-file>` binds
those inputs before any Docker call. Default development behavior is retained.
Production is not an accepted environment. This adds a guard to the existing
restore path; it creates no new backup service or deployment stack.

Copy [the staging template](staging_restore_manifest.template.json) outside the
checkout beside the private provenance and approval records. All evidence paths
in the manifest are relative to its directory; escaping paths and changed hashes
are rejected. Fill exact source commit/tree/archive identities already required
by the restore runner. Use a reviewed `repository@sha256:<digest>` for PostgreSQL
15.8; no image is pulled, built or chosen automatically. The restored server's
numeric version must equal 150008. The target ID must start `costflow-staging-`,
the fresh database `costflow_staging_`, and reviewed source/target fingerprints
must differ. Do not copy credentials, DSNs, dumps or real business data into Git.

The `backup-provenance.json` record has exactly these keys:

```json
{
  "schema": "costflow.backup_provenance.v1",
  "complete": true,
  "readback_verified": true,
  "source_fingerprint_sha256": "<reviewed source fingerprint>",
  "dump_sha256": "<actual hash of the existing backup export>",
  "completed_at": "<timezone-aware completion timestamp>"
}
```

It must describe a completed/readback-verified backup no older than 26 hours,
bound to the exact dump bytes and source fingerprint. The separate approval
record has exactly these keys:

```json
{
  "schema": "costflow.staging_restore_approval.v1",
  "environment": "staging",
  "target": "<copy the manifest target object here>",
  "source": "<copy the manifest source object here>",
  "image": "<copy the exact immutable image reference>",
  "postgres_version": "15.8",
  "backup_provenance_sha256": "<actual provenance record hash>",
  "max_incremental_usd": 0,
  "existing_resources_only": true,
  "preserve_owner": true,
  "preserve_acl": true
}
```

Operator assertions are bound by their bytes, not independently authenticated;
the result explicitly records `external_assertions_verified=false`. Review live
provider/DB identities and authorization before execution. A plan receipt never
qualifies a backup, approves actions or proves an external record true.

Use the existing restore invocation with the new flags, an explicit new
`--json-out` outside the repository, and the retained application-restore gate
as `--verify-command`. That command must start with the same Python executable
and this checkout's `scripts/phase9_application_restore_gate.py`, include
`--apply`, and bind the exact database/source identities and all existing gate
input/output flags. Its `--json-out` must equal
`--application-restore-evidence-out`. No arbitrary verifier, duplicate flags,
owner/ACL weakening or alternate Docker/libpq routing is allowed. Plan mode is
the default and calls no external process. Actual apply uses only the local
`unix:///var/run/docker.sock`, a new uniquely owned container and the existing
identity-verified cleanup. It still destroys that disposable restore container
after verification; this is not persistent staging deployment.

### Explicit current 2.4.6 restore compatibility

The restore runner and application gate now accept explicit
`--release-version 2.4.6`; both retain the historical 2.2.2 default. Current
restoration requires staging mode and the reviewed `costflow_staging_` database.
Add that version flag to both commands, including the verifier after
`--verify-command`. The portable manifest template now carries
`source.release_version=2.4.6`, and its approval must copy the same source object.
For a historical 2.2.2 manifest, omit that extra source field. The 30,685 active
source and canonical snapshot assertions remain unchanged for both versions;
synthetic or smaller data cannot satisfy this formal production-data contract.

The expected-data capture and business verifier select the current schema only
with `COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION=2.4.6` in their process inputs.
The application gate supplies that selection to its child verifier. Capture
still needs the existing approved source commit/tree/archive/canonical hashes,
backup dump hash and independently reviewed database fingerprint. No current
expected manifest was captured under this repository-only task. Capture and
verification keep their existing transaction, row-content, RLS, least-privilege,
account/MFA and runtime-permission assertions.

Current schema inventory binds all SQL migrations 001–086, including the 056
rename from `cloud_worker_master` to `business_retired_worker_master`: 119
business tables rather than the historical 86 tables through 042. A current
expected manifest must match that catalog and complete exact table set; old
schema facts cannot be relabeled by changing a version string. Migration
rollback/reapply still runs the retained executable path and its actual 013–086
catalog. The current aggregator checks its exact repository catalog hash in
addition to source identity, ledger verification and both equal contract pairs.
The independent review exposed the incompatible first-apply expectation for a
fully restored current ledger. Current execution now requires the explicit
086-only snapshot rehearsal described above; schema and receipt compatibility
alone still do not make it operational.

Current formal BUSINESS loading uses the existing executed-evidence validator
with explicit version and commit/tree pins, rehashing producer files and keeping
all source/oracle invariants. The application gate binds the expected-manifest
digest before child execution. Its terminal receipt marks execution only after
successful child verification; the outer current restore refuses a legacy,
missing-execution, unverified, wrong-source/canonical/target or incomplete
rollback receipt, even if it says `ready=true`. Binding backup provenance alone
does not produce a successful restore. Historical schemas and receipt contracts
retain their previous behavior.

Local validation: 168 focused capture/verifier/application/restore contracts and
their BUSINESS binding dependency pass with existing Python 3.13.7 dependencies;
touched-source Ruff and syntax checks pass. All external connectors and process
runners are mocked. Version rejection is checked before any dump restore.
Only local mocked tooling contracts/static checks have been run. No Docker, DB,
registry, deployment, CI, signing or production operation is covered. Existing
historical 2.2.2 source/schema contracts remain, while the explicit 2.4.6 path
has only local tooling validation and no real restore qualification. The production API
Dockerfile still has a floating Python base/unlocked dependency installation;
do not reuse it as a reproducible staging image. The synthetic performance
Compose entry requires its workload-owned fixture bootstrap and is not a
persistent staging stack. Neither was silently repurposed.

Next bounded operational authorization, if those exact prerequisites are
available: read-only inspection of an already approved isolated local Docker
runtime and its existing pinned PG15.8 image, plus private existing backup and
target/approval records. No new resource or network/security change is needed
by this tooling. A real restore additionally requires separately reviewed
application fixtures and explicit execution authority; missing resources or
records keep that step blocked. Current-candidate execution still requires an
actual approved 086 expected-data capture, executed source-pinned BUSINESS
scenario/gate and retained oracle provenance, exact immutable backup bytes and
an approved existing isolated PG15.8 image/runtime. The missing legacy oracle
tag is unchanged. Persistent TLS/API staging remains unimplemented and needs
its own repository work before operational acceptance. Incremental monetary-spend limit stays
USD 0; no host purchase or CI consumption is a prerequisite to local preparation.

**Cost limit: USD 0 additional charges.** Reuse already paid resources or
verified included allowances only. No new VM, paid staging, certificate service,
CI overage, storage overage or production experiment is authorized. Cloud CI
still consumes metered minutes: [GitHub's billing rules](https://docs.github.com/en/actions/concepts/billing-and-usage)
say private repositories receive plan-dependent included minutes/storage and
charge beyond them. Verify the actual account's remaining allowance and an
existing overage block before any run; do not infer free capacity from a timing
API returning zero. If either is unverified, the run stays blocked. Local
THUAIXIN hardware already paid for can look cheaper because its marginal
hardware charge is hidden; the user authorized only one read-only signing
inspection there, not local development. That inspection failed before opening
the machine, so it established no current certificate fact.

The user ordered the complete cloud plan before any further performance work.
Current product candidate and local harness checkpoint: branch
`local/costflow-regression-restore-20261001`, commit
`5aa8328926ce3b1076210d16fbb5e494945e9e4c`, tree
`a07b1323b4e28ea4243c01c4aa2d7973009ba7f1`. The one uncommitted
performance-document review and its exact patch are preserved at
`/workspace/costflow-bundle-profile-20261001/cloud-plan-stop-checkpoint.json`.
It records a rejected design, not an accepted product change. No new benchmark,
CI, push, resource creation, authentication or production action followed.

| Gate | Repository preparation | Operational status |
|---|---|---|
| Cloud development foundation | Python 3.13.7 hash locks, reproducible entry, isolated Linux 1k/1.5k four-editor smoke; targeted hosted Windows/PG finance runs | Those scoped runs passed; full cloud plan incomplete |
| Complete A/B/C | Exact-node lane and C orchestration in [regression/restore plan](CLOUD_REGRESSION_RESTORE_NEXT.md) | Collected locally on earlier source, not executed as one complete final-candidate gate; historical failures remain |
| Isolated staging | Existing PG migration/restore and runtime tooling; disposable API+PG on an included Linux runner is the first zero-charge candidate, with synthetic data and loopback TLS | Included quota/overage block and actual runner execution unverified; a persistent separate staging host is unavailable unless an already paid isolated resource exists |
| Interactive Windows | Existing signed GUI/Sandbox generator, Full Setup checks and unsigned build entry; included Windows runner can run native/offscreen and package checks | No verified licensed interactive cloud session; hosted automation cannot be called visible GUI/UAC acceptance, and no new paid VM is planned |
| Signing | Signed-build manifest, Authenticode and signer matching tooling | Current certificate, subject/service eligibility, existing custody and current-candidate signed bytes unverified; no new signing service is planned |
| Production backup → isolated restore | Existing read-only backup inventory, migration/reapply, business restore and application restore gates | Shanghai Lighthouse identity is visually suggested but unbound to authorized access; exact DB backup coverage and no-charge isolated restore target unknown |
| Formal performance / release | Workload and release controls exist | Exploratory performance work is frozen. Formal performance remains in the master plan before release-final signing; no release or production readiness claim |

## One local evidence-binding entry

Copy [the template](cloud_full_plan_manifest.template.json) to a new private
location outside the repository. Fill it with **identifiers and evidence files
only**: no DSN, password, key, certificate private material, backup dump, real
source file or browser profile. Each evidence entry has an absolute local path
and its actual SHA-256. The source commit/tree must equal a clean checkout and
`lock_sha256` must match `requirements/cloud-locks.json`. The staging endpoint
must use a separate HTTPS hostname, which may be loopback on a disposable CI
stack with its own verified TLS certificate. `cost_policy` fixes incremental
spending at zero and requires external evidence of included usage and an
existing overage block. The Windows VM and isolated restore target
must have different identities from production. Source evidence should identify
the resource, approved scope and exact target; a path/hash by itself does not
prove its content true.

Run locally, with a new output path:

```text
python scripts/cloud_full_plan_preflight.py --manifest <private-manifest.json> --output <new-report.json>
```

Missing fields, unreadable or changed evidence, dirty source and absent approval
records yield exit 2 with field names only. A complete set yields
`evidence_bound_unverified` and exit 3, **never a PASS or authority to execute**.
Both outcomes are nonzero so a shell chain cannot treat this inventory as an
execution gate. Operator review and the existing executable gates remain
necessary. The provided blank
template is deliberately blocked.

## Existing execution and acceptance owners

Updated 2026-10-03: the completion agreement includes every unfinished item
below. The parent coordinates one implementation owner per scope and merges
reviewed commit/tree pins; the Linux integration writer does not edit Windows
or restricted-ops implementation files concurrently. Preparation and ordinary
repository tests/publication are approved. This plan is not action-time authority
for signing-key transfer/use, persistent credentials, expanded server access,
CA import, production mutation or deployment. Those operations require the
owner's approval of the exact identity, action and recovery path when performed.

- **Linux integration writer; parent accepts:** complete the fresh synthetic
  cluster gate on the eligible included runner with the retained resource,
  identity, deadline, zero-spend and cleanup guards. The first hosted activation
  failed during setup; retain that failure independently of the corrected run.
  Acceptance requires all15 real provider/shipping session checks, all17 fresh
  proofs, TLS1.2/1.3, distinct source/target clusters and every positive owned
  cleanup assertion. This remains synthetic evidence; persistent full-stack TLS
  and actual production backup restoration require their own receipts. One
  corrective execution was separately authorized on frozen repair `f83fe16b`,
  tree `940a1e88`; activation `47c9943d`, tree `4b382e2b`, runs
  [37082582776](https://github.com/justintanghx/CostFlow/actions/runs/37082582776).
  The corrective run passed with original receipts retained; no further
  automatic retry is authorized. The Linux writer also owns preparation for
  complete isolated full-stack staging: identify an already eligible private
  zero-incremental-cost target, bind provider/account, manifest/source, independent
  DB/network and TLS identities, and run the retained complete provider/API,
  permissions/pooling, migration/rollback and application readback gates with
  Auth/Business/Admin/AI coverage and positive cleanup after exact execution
  approval. Bounded four-container results do not certify the production
  ten-container stack or Supavisor. No persistent staging host is presumed
  available and production cannot be repurposed as that target.
- **Windows worker; Windows operator accepts:** correct the current diagnostic
  guard using independent process and visible-window evidence, with regression
  coverage that still blocks a genuine security prompt or unknown observation.
  Process presence alone cannot establish what was displayed. Preserve OS trust,
  SmartScreen, UAC and signature assertions and host security settings. Then
  execute actual install/login, focus/paint, second-instance handling,
  two-client convergence and the complete baseline2.4.5-to-candidate2.4.6
  shipping updater path on an eligible licensed isolated Windows host. Retain
  hashes of installed/launched images, visible UAC accept/deny, automatic update
  notification/user confirmation, cancellation/no-drift, uninstall and safe
  rollback. Direct Update.exe invocation, offscreen tests and historical CMS or
  DPAPI passes cannot fill these cells. Use the existing
  [current candidate boundary](CLOUD_DEVELOPMENT.md#current-246-windows-inputs-and-generator-boundary)
  and [manual matrix](CLOUD_DEVELOPMENT.md#exact-manual-windows-terminal-matrix-all-unverified),
  not a second checklist. Reject an old-writer downgrade until manual-cell
  compatibility is proven.
- **Windows/signing worker prepares; existing leaf-key owner approves:** bind
  the current eligible signing identity, leaf certificate and matching existing
  private key to the frozen candidate and signed-build/promotion manifest.
  Prepare a protected, task-scoped cloud handoff with explicit custody and
  deletion/readback evidence; the owner must approve the actual key transfer
  and signing operation. Keep keys and credentials out of chat, Git, CI
  artifacts and receipts; do not create persistent credentials or import a CA.
  Build/sign immutable assets once and verify actual bytes, SHA256, signer,
  source/archive and launched image. Record certificate chain, timestamp and
  actual native OS trust separately from cryptographic signature validity and
  visible SmartScreen state. Historical signer evidence does not prove current
  key availability, chain trust or signed candidate acceptance. Unknown trust
  remains unverified; secure handoff does not itself close the Windows gate.
  Independent integration review of disabled implementation `e57eab2a` found
  cleanup ownership on collision/partial failure was a preactivation blocker.
  Repair `77bbf747a884e62f7dcad253aee34e60789375be`, tree
  `e1fda7bc4f06206cedd501cdab9b0061ae18bd1d`, is **repaired offline; native
  qualification remains open**. Cleanup retains successful creation handles
  rather than reacquiring deletion authority by name/thumbprint; uncertain native
  outcomes preserve unowned material and block publication. Version-2 receipts
  require positive creation, verified identity, deletion success and absence.
  The worker reports 267 focused tests including 33 fake-API ownership/file cases;
  those checks do not qualify Windows CNG/store behavior, actual cancellation or
  trust. Exact repaired-implementation native rehearsal and custody/execution
  approvals remain required. This ordinary disabled merge authorizes no native
  test, key, store, credential or signing action.
- **Restricted-ops worker prepares; production owner approves each connection:**
  prepare the fixed-command TAT route against the exact approved account,
  Shanghai region and live instance identity. First establish availability and
  the approved command/response contract. Before each actual invocation, obtain
  precise approval of the command, target, duration/output bounds and sanitized
  readback. Acceptance requires a successful bounded connection and the exact
  allowed inventory result, with invocation identity and observed exit status.
  No generic remote shell, arbitrary command forwarding, new persistent
  credential, account/key, agent installation, firewall change or wider grant
  follows from agreement to this plan. Do not substitute console metadata for
  host/PostgreSQL evidence or assume TAT is already available.
- **Restricted-ops worker; backup/production owner accepts:** establish actual
  backup coverage of the live production PostgreSQL database, including its
  database fingerprint, container/volume identity, roles/memberships,
  extensions/configuration and any required non-database files. Verify existing
  completed provider/export references and their age, scope, hash/readability
  and RPO; a managed-database policy is insufficient for PG in Lighthouse.
  Obtain an approved private isolated restore target distinct from production
  and bind the independent current BUSINESS expected manifest/source identity.
  Execute the existing application restore gate for migration rollback/reapply,
  roles/ACL/RLS, business facts and application readback, measuring recovery
  time and retaining positive cleanup. Use explicit current release-version
  inputs; the historical2.2.2 default does not qualify2.4.6. Confirm the existing
  off-host provider/server/OneDrive retention through actual completed,
  readable/restorable copies, expiry and owner-controlled encryption custody.
  Keep current plus verified rollback evidence under the existing policy;
  neither local cache nor a retention policy alone proves recovery. Follow
  [restore preparation](RESTORE_PORTABILITY_PREPARATION.md) and
  [accepted backup evidence](STORAGE_LIFECYCLE_RUNBOOK.md#6-backup-evidence-accepted-by-deployment);
  create no parallel backup stack, storage purchase or production restore.
  `phase9_ops_backup_restore_monitoring.py` remains read-only by default;
  restore-drill and monitoring installation are separately approved actions.
- **Parent/release owner; restricted-ops worker executes approved operations:**
  prepare release-specific controlled deployment and rollback against one frozen
  current version/commit/tree, signed packages, prebuilt image hashes and
  configuration. Bind accepted backup evidence, disk headroom, current and
  rollback identities, data-compatible recovery commands and stop triggers
  before mutation. The owner approves the exact production target, command set,
  mutation window and recovery path at execution time. Retain four-entry
  Auth/Business/Admin/AI smoke, hostname/CA-verifying TLS, closed debug/docs
  surfaces, image/configuration and asset readbacks, feed-last promotion and
  actual update canary before version-floor/main/tag/release finalization.
  Verify rollback/readback for the release's immediate predecessor rather than
  borrowing historical commands or receipts. Follow the retained
  [cutover safety and rollback evidence](CLOUD_CUTOVER_RUNBOOK.md#production-release-entry-safety)
  subject to its historical-version notices and the
  [storage/deployment guard](STORAGE_LIFECYCLE_RUNBOOK.md#6-backup-evidence-accepted-by-deployment).
  Production never builds images; a failed preflight blocks deployment.

Full cloud acceptance remains pending until the relevant provider/API/TLS,
current signed Windows install/UI/upgrade, actual backup/isolated application
restore and rollback evidence bind the intended frozen candidate, with the
retained BUSINESS, PRODUCT and full quality gates satisfied. Missing independent
oracle provenance remains a blocker; do not derive expected facts from the
restored output or relabel synthetic receipts. The parent records acceptance
before starting performance or broad A/B/C work. Formal performance and final
release signing/promotion then retain the master plan's order; candidate signing
needed for Windows qualification is not a final release promotion. No production
deployment or persistent resource is authorized by this planning update.

### Candidate producer compatibility (local unit qualification only)

The existing `phase9_product_behavior_runner.py collect` and
`phase9_product_behavior_parity.py evaluate` commands now accept explicit
`--release-version 2.4.6`; omitting it preserves 2.2.2. Current evaluation also
requires `--source-commit` and `--source-tree` matching `--current-ref`.
Collection retains its exact clean-checkout requirement. The version and source
pins pass through BUSINESS binding, loopback runtime validation (including child
process selection), and report revalidation. Runner/report v1 schemas remain;
the report copies the validated evidence identity, never relabels old evidence.
Nonexecuted/unverified receipts, changed bytes, source/version mismatch and
missing oracle provenance remain failures.

Synthetic unit fixtures verify producer-to-report-to-v2-GUI binding and the full
unit action/import manifests. They do not certify real signed bytes, PostgreSQL,
interactive Windows, installation/update or release readiness. The remote
`v2.2.0-phase9` oracle tag remains missing, so the shipped oracle gate stays
blocked. The v2 host acceptance aggregate remains unverified with manual Windows
gates pending. Complete cloud-chain setup under **USD 0 incremental monetary
spend** before any performance or broad A/B/C run; this compatibility work grants
no execution, signing, trust-store, resource or publication authority.

### Read-only Windows diagnostic census preparation (2026-10-03)

The previous one-shot snapshot run `37102119525` failed at
`snapshot-first / guard.scan / snapshot.names.type`; the returned name's
actual type, length and contents were not measured. Do not classify this as
an empty-name or benign-OS case, and do not repeat that snapshot run.

A separate disabled census candidate now records bounded shape facts for every
returned process and every returned top-level input-Default desktop window,
within 1,024-process, 256-window, 1 MiB and 90-second controller bounds. Independent
field anomalies continue; enumeration, rows attempted, fields measured, readback
stability, caps and anomalies are separate facts. The collector is terminal and
reaped before the controller owns sequential, identity-revalidated root-only UIA
probes. Numeric target associations are temporary private files, removed before
artifact upload. The sole private receipt expires after one day. The reviewed
v2 preparation retains targeted empty-name/churn process PID, parent PID,
Toolhelp executable basename, creation FILETIME and independent Win32/native
image-query outcomes in this private receipt. Full paths, commandlines,
environment, credentials, captions and raw HWNDs are excluded. Executable
basenames are bounded; unavailable or excluded values remain unknown.
Toolhelp labels are explicitly unbound to the later process handle; measured
creation timestamps and their comparisons do not qualify an identity. Native
query and cleanup failures retain separate sanitized outcomes and independent
fields continue.

The [pinned psutil Windows backend](https://github.com/giampaolo/psutil/blob/release-7.2.2/psutil/_pswindows.py) can return an empty process-name string when
its native executable lookup returns empty. [GetClassNameW](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getclassnamew) returns Unicode text;
its positive character count is the API success condition. Existing process-name
length and class-count restrictions remain strict acceptance policies; asset
filename ASCII grammar is not an OS process/class-name grammar. The census
records those policy comparisons without changing or satisfying them. All
acceptance/release flags are immutable false. It does not hash or qualify owner
images, verify signers, access profiles, run the product, install anything,
change trust, or use signing keys. Child/message-only/secure-desktop windows and
transient objects between reads are outside the stated enumeration scope.

Local synthetic tests and independent review precede freezing the candidate.
This preparation grants no push or Actions activation: the parent must confirm
one exact candidate and current included minute/storage headroom before a single
bounded run. No qualified restore rehearsal or 086 run is repeated.

The completed v1 census (run 37106509100, attempt 1, 137 seconds) established
complete bounded collection, but unknown UIA property types and one unidentified
ordinary empty process name still blocked fields/stability acceptance. The v2
candidate records actual VARIANT tags, read/check/clear HRESULTs and canonical
[`CheckNotSupported`](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomation-checknotsupported)
results before clearing each owning VARIANT. The borrowed by-value ABI copy owns
no references. Unsupported, invalid or failed modal/offscreen reads stay unknown.
At most two additional process enumerations retain transition identities and
reconciliation counts; the initial instability is never replaced by a later
stable result. The v2 census subsequently executed once as run 37109976829, attempt 1 (125 seconds).
Its bounded collection completed; field/stability acceptance remained false.
Canonical unsupported modal/window-pattern values stayed unknown, and private
empty-name/churn details identified the global scan's unrelated observations.
It supplied no Windows product/install/signing acceptance. No census is repeated
for the operation-scoped historical diagnostic preparation below.

## Operation-scoped historical Windows diagnostic preparation

The offline completeness correction now carries private field and snapshot-close
failures through UIA enrichment. It can also promote a healthy pre-UIA incomplete
receipt only after the actual UIA measurements complete. Collection completeness,
field measurement and identity stability remain separate predicates.

The revised historical guard binds each allowed per-job baseline HWND to its
class, owning process birth/path/hash/session, cached Microsoft signer proof and
measured geometry. Its finite roles are Progman, Shell_TrayWnd, exactly five
cloaked empty DummyDWM listeners, cloaked Edge UI helper, an empty nonpresent
PseudoConsole root and a proved nonmodal Windows Terminal root. Canonical UIA
Not Supported remains unknown and is inapplicable only under the exact non-window
role proof. Product WindowPattern/modal/dialog proof remains strict. Baseline
interactive roots also receive a read-only RawView descendant warning scan,
bounded to 128 nodes, depth 8 and the existing owned observer deadline. Unknown
providers, warnings, caps, failed reads/cleanup and changed relevant identities
stop. No names, captions, values or input are read or sent by that scan.

No-enumerated-input-Default-root process inventory is unqualified telemetry;
churn and unavailable names there do not approve an image or prove warning
absence. Every actual enumerated window owner remains strict. Setup/product/
updater ownership adds retained query-only native handles, exact launcher-handle
PID/creation/path binding, parent birth/path, exact file hash and fresh readbacks.
Unclassified owned descendants stop; cleanup operates only on proved owned
identities and records retained-handle closure debt.

The disabled historical workflow's prepared unique activation branch is
`cloud/windows-operation-guard-activation-20261003`. It reuses only the pinned
public 2.4.6 Setup/full-package identities and byte-preserved public proof from
existing prepared inputs; no package, profile, key or trust-store operation is
performed during preparation. A separate source-bound fixture and eight exact
workflow pins are reviewed locally before the parent considers any activation.
The existing windows-2025 / 18-minute job / 12-minute applied-step caps, one fresh
push trigger, one attempt and sole one-day private receipt are retained. This
preparation grants no publication or CI authorization. Fresh included-minute/
storage/zero-overage evidence and exact parent approval are still required.
Actual historical install/UI, current product, signed release, 2.4.5 baseline,
upgrade, BUSINESS and consumer SmartScreen qualification remain unexecuted or
unqualified by this change. `nativeTrust=false` is no release qualification.

The parent subsequently authorized exactly one attempt using fresh included-minute
and zero-overage evidence. Run `37114708393`, attempt 1, failed in
`desktop_preparation` before DPAPI, profile access, loopback, Setup or product
launches. Public-provenance checks completed, but the passive guard did not pass:
an unapproved visible dialog and incomplete descendant-clearance observations
remain blockers. The reported signer-change predicate compared a missing current
entry's `{}` default with a missing baseline entry's `None`; it did not prove a
signer mutation. The local `cloud/windows-guard-diagnostic-fix-20261003` branch
aligns those comparison defaults while preserving rejection of absent trust.
Synthetic tests also distinguish permitted canonical NotSupported witnesses from
dialog, modal, focus, owner and unknown-property failures. Existing private
evidence lacks dialog text, its owner's signer/lineage and the failed descendant's
property witness, so it cannot certify the dialog's purpose or exact subtree
failure. This offline correction grants no retry or broader diagnostic authority;
any next native plan requires independent review and fresh parent authorization.

The subsequent local targeted diagnostic preparation implements an exclusive
read-only entry path before asset/profile/apply handling. It selects a unique
fresh performance-dialog root by exact raw class and native System32 owner path,
then binds its actual HWND/PID/birth/image hash/session; filename matching does
not confer trust. Missing or ambiguous targets stop without substitute text or
a general census. Three existing interactive baseline roots retain every typed
property/HRESULT/VARIANT/CheckNotSupported/cleanup witness for their first rejected
descendant. Private Title/UIA Name fields have 512 UTF-16-unit and 2048 UTF-8-byte
caps; unbound/foreign owners receive no text reads. Exact window/process binding
is rechecked immediately before Title and each selected UIA Name read, with
post-read checks retained. The parent rejects malformed nested witnesses and
complete claims without all four stable roots, source/selection/desktop proofs
and desktop-close completion. Owned-worker failures retain their sanitized
launch/timeout/output/reap facts privately. Owner and one immediate
parent receive cache-only public-signer/identity readbacks. This neither dismisses
dialogs nor changes performance settings, input, focus, trust or guard acceptance.
The disabled source-bound workflow caps the job at five minutes, capture at one
minute, and the sole private receipt at one day. It downloads no product assets,
does not set up WinAppCli, and cannot enter DPAPI/install/UI execution. No next CI
is authorized by this preparation. Inspected pinned official provisioning source
contains no explicit performance-dialog invocation; that is not attribution of
the actual VM's dialog purpose.


The coherent guard run [37123232110](https://github.com/justintanghx/CostFlow/actions/runs/37123232110)
on source `8ce558d2d46f459c00cefed79d28a66c2f7727ea` failed before DPAPI,
profile access or product execution. Public historical provenance passed; product
native trust remained false (`0x800b010a`), so no release qualification follows.
A canonical unsupported Name on a baseline Terminal Tab and taskbar Pane stopped
the body scan; the exact OpenConsole owner lacked embedded trust (`0x800b0100`)
and catalog trust was unmeasured. No performance dialog existed in that snapshot.

The reviewed operation rule prepared after that failure serialized canonical
unsupported Name as unknown with VT_UNKNOWN, CheckNotSupported true,
and read/check/clear S_OK; it supplies no text or warning/benign proof. Only bound
Tab/Pane descendants of finite exact baseline roles could continue inspection in an
operation that prohibits global input. Structural completeness is distinct from
text coverage; descendants, warnings, identity, geometry, security desktops,
unknown interactive roots, modal/Window controls and limits retain their gates.
Positive performance labels and product Name assertions remain mandatory.
[Tab's Name requirement](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-supporttabcontroltype)
and [Pane's property/pattern contract](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-supportpanecontroltype)
explain the operation scope; missing Pane Name is still an accessibility deficiency.

Every visible owner with a closed exact FILE NOSIGNATURE result now selects a
separate cache-only catalog measurement. Eligibility includes actual Windows
Explorer, direct System32 executables and the exact native ProgramFiles Terminal
package's WindowsTerminal/OpenConsole members. Held file identity and raw hash,
native member hash, registered CatRoot catalog, WinVerifyTrust success, Microsoft
provider leaf, readbacks and cleanup remain required; a package filename or catalog
signature alone grants no role. Missing catalogs remain a blocking unknown.
No new native run, publication, dispatch, signing, trust/input/settings change or
release is authorized. Existing job/step/receipt caps remain 18 minutes,
12 minutes and one day; full 086 rehearsal is unaffected and is not repeated.

The approved operation-rule attempt [37125468438](https://github.com/justintanghx/CostFlow/actions/runs/37125468438)
completed with failure on candidate `22e49b44501d0d33e055479c83285fb35e2f0f8f`.
All 55 public provenance checks completed; Setup, DPAPI/profile access and product
startup were not reached. Tab/Pane traversal progressed to unsupported List/Group
Names. A distinct owned System Properties dialog contained an actual temporary
paging-file resource/configuration notification and an observed OK button. Its
Microsoft catalog/member verification passed; that proves owner identity, not the
button's action or benign warning semantics. This notification is distinct from
UAC/SmartScreen execution consent. The partial body does not establish all controls,
IDOK or InvokePattern. No acknowledgment, settings change or retry was performed.

The next local repair uses the complete sourced UIA operation matrix in
`scripts/cloud_windows_uia_contracts.py`, rather than adding one control exception
per run. Its 39 classified standard nonWindow types retain canonical unsupported
Name as unknown under the exact trusted baseline/no-global-input structural gates;
Custom requires independent classification and Window remains excluded. This does
not declare Names optional or providers conformant. Content/product/action targets
still need measured text; a Name may be a label or summary instead of contents,
so getter coverage does not prove all displayed text or warning absence. Positive
performance-profile action/item/text labels remain required. Actual WindowPattern,
dialog/modal, owner/geometry, security desktop, unknown roots and limits retain
independent gates. Warning text now finishes the same bounded read-only body for
characterization, and both body and scan retain a warning flag that denies admission.
No additional census or action is introduced. Any future one-shot acknowledgment
requires fresh complete exact notification/button/owner proof, explicit parent
scope approval and post-action reobservation; old hosted-runner IDs cannot be used.

The owner approved exactly one OK acknowledgment of this verified paging-resource
notice on the ephemeral GitHub VM. `scripts/cloud_windows_paging_ack.py` prepares
that separate opt-in action worker; its UI/API/identity model does not claim proof
of closed-source callback internals. The exact current notice, complete sole-button
body, native Button/IDOK, enabled/on-screen child, typed Invoke and element identity,
process birth/image/member-catalog and owned-window chain must all agree freshly.
Canonical unsupported nonapplicable patterns remain unknown. The existing owned
base-Python worker boundary has a 35-second launch / 30-second internal cap; an
exclusive durable per-run intent consumes the scope before Invoke. No timeout or
uncertain response retries. The ordinary guard remains unchanged by default; this
profile adds a persistent `guard.paging_configuration` stop on any visible window
of the exact SystemPropertiesPerformance image, including a later new process.
OK may open a configuration page; no such page or other warning is acknowledged or
modified. A single wrapper receipt retains action/ledger/worker evidence and the
unchanged historical receipt. All release/native product-trust assertions remain
independent. Source preparation and synthetic review do not authorize a native run:
parent confirmation of the frozen candidate and current included-budget headroom
is still required before publication/activation. No new native action occurred.

The subsequently approved exact source `823f37cc` / activation `2902d09a`
ran once as [37134041139](https://github.com/justintanghx/CostFlow/actions/runs/37134041139)
and failed before dispatch: zero Invokes, no consumed intent, normal owned-worker
exit/reaping, and no historical DPAPI/Setup/cold launch. Its 1746-byte artifact
retains `paging.post_warning_or_unknown`, but not the rejected root or inner
predicate; neither notice presence nor the root's purpose can be inferred.
The isolated evidence repair retains existing role diagnostics, the first failure
stage, actual zero/one/two observations with explicit validation state, and existing
observer checks in a private 256-KiB peer record nested into the same 1-MiB wrapper.
It performs no extra native read and preserves the primary action failure when
evidence persistence fails. Ordinary OS baseline readability is distinct from
targeted interaction risk; this unidentified rejection is not reclassified as
benign. No new warning permission, admission exception or retry is introduced.

The next exact run [37137346703](https://github.com/justintanghx/CostFlow/actions/runs/37137346703)
retained two complete native snapshots and stopped before Invoke at `select_before`
with `paging.body`. GetParent returned the popup's same-process hidden owner, and
the raw UIA tree included standard TitleBar/Close chrome; zero-parent and exactly
three rows were incorrect matcher assumptions. Offline replay also identified
canonical unsupported Terminal Name and offscreen taskbar Name/geometry coverage.
The consolidated preparation uses the existing `Setup --silent --installto` and
direct hash-bound application launch without paging input. A default-off historical
option observes only the exact preexisting catalog/body/owner-bound notice.
Finite trusted non-target OS roots retain partial text/geometry coverage as unknown
telemetry under no-global-input scope; no missing subtree is completed or declared
warning-free. Target/owned-process controls, secure desktop, UAC/SmartScreen,
actual measured warnings and unexpected interactive roots remain blocking.
This is local source/offline preparation; no further native run is implied.

The authorized direct run [37140895453](https://github.com/justintanghx/CostFlow/actions/runs/37140895453)
passed native provenance, the finite OS baseline and distinct-process DPAPI checks,
and actually started silent Setup. It stopped before Setup completion/exit readback
at `guard.observe`: the second observation failed projected UIA `descendant_scan`
stability. The differing pair/root was not retained, so neither benign background
churn nor a product/security failure is established; zero cold launches followed.
The follow-up preparation makes the direct observer mode explicit, false by default,
at both intra-observation and inter-observation comparisons. Every finite non-target
OS root must independently pass identity/trust/no-warning/applicability checks in
each capture; descendant text/node/layout/focus telemetry can vary while raw facts
and unknown coverage stay intact. Native root geometry, process/window ownership,
unknown/owned/product roots, performance/action bodies and security barriers remain
strict. No retry or new Windows execution is implied by this preparation.
The direct observer also retains one source-bound private failure-evidence peer:
actual inner/outer samples, explicitly labelled prior captures and bounded concrete
field differences. It adds no native reads and never substitutes for admission.
Compression, decoding or existing output-cap failures remain secondary evidence
debt; the first guard failure is preserved. Raw pairs share the existing one-day
private retention and are excluded from public failure summaries. This repair is
synthetically tested preparation until a separately bound native run executes.

The separately authorized [run 37145358756](https://github.com/justintanghx/CostFlow/actions/runs/37145358756)
started silent Setup and retained the actual failed native comparison: six windows
of the frozen application image disappeared; Setup exit was not recorded and no
cold launch followed. This is a measured window-coverage failure, with window
purpose/parentage unmeasured. The subsequent local repair makes no-input Setup
waiting depend on its retained process identity, bounded deadline, exit and installed
outputs. Unrelated desktop churn stays unqualified and untouched. Later GUI reads
and WM_CLOSE require a source-bound, exact current target proof inside the existing
15-second owned observer, plus a final native readback before closing that HWND.
Root rejection facts and pre-cleanup exit observations are retained; exit zero alone
does not qualify installation. No security prompt is confirmed or bypassed, and no
warning-absence claim is made. Default strict and paging-acknowledgment contracts
remain separate. This repair is local synthetic preparation, not a new native run.

## Existing Shanghai Lighthouse and connection path

The user's console screenshot shows Shanghai zone 2, instance ID displayed as
`lhins-aj1j9uqu`, Ubuntu 22.04/Docker 26, running, 4 CPU/4 GiB, 40 GiB SSD,
and a 300 GiB/month transfer bundle at 3 Mbps. These are visual observations,
not a live identity or capacity readback. The key field says “前往绑定”; it does
not establish whether an SSH key is already authorized inside the OS. This is
the **production** host, so its apparent spare CPU/disk or included transfer
cannot justify staging tests, GUI work or a backup restore on it.

For future read-only inspection, first confirm the exact instance ID and
authorized route in Tencent's console. Tencent documents login to an existing
Lighthouse Linux instance by [SSH with an associated key or password](https://cloud.tencent.com/document/product/1207/44643);
[CAM](https://cloud.tencent.com/document/product/598/18564) can separately
scope console/API metadata visibility. The current unfinished connection work
is the restricted-ops worker's fixed-command TAT preparation described above;
its availability and each exact invocation still require owner verification and
approval. An already approved SSH identity, verified host key and read-only OS
role remain an alternative only within their existing authorized scope. This
plan creates neither route nor credential. Do not put an SSH key in Git, CI
artifacts or chat, reuse a production DSN, bind a new key, alter the firewall or
probe the public host under this preparation. Console-only read
access can inventory provider backup metadata but cannot by itself prove
Docker PostgreSQL backup coverage or restore success. Any new OS account/key,
network rule or resource needs a separate exact approval and zero-cost check.

Previous release documents show genuine signed 2.4.6 application bytes and
Windows Sandbox updater acceptance with signer thumbprint
`91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`; 2.4.0 records a validated
signer chain. This proves the historical signing route existed. It does not
prove a current certificate, private-key availability, legal subject/service
eligibility, or that the new candidate was signed. The attempted read-only
THUAIXIN inspection did not reach the host, so those facts remain unknown.

Before any later execution, bind the final candidate commit/tree/locks and
recollect the retained node inventory on each OS. Runner versions, included
minute/storage headroom, zero-overage setting and short artifact retention
need verified readback. The older C-only $1.96 calculation predates the later
foundation compute and is superseded by the USD 0 incremental-charge rule.
If included headroom or an isolated resource is absent, stop that gate and
report the remaining coverage gap. All failed and skipped coverage remains
visible.
Signing preparation can proceed now, but the master plan places the formal
performance gate before the final signed build. This handoff does not reorder
that release sequence.


## Qualified historical Windows milestone integration — 2026-10-03

Run37155692769 attempt1 passed only the exact historical2.4.6 infrastructure lane
on source `1cd42f80c3f3da4c38a29e965e726d5ba54ec44e`, tree
`6caf4d4b9210ec32af4d875534ada92148962f28`. The
[closed public archive](qualification/archive/2026-10-03-windows-historical-milestone/README.md)
records independently verified metadata/receipt bindings and the remaining false
qualification gates. Exact source identity, session and owned action requirements
remain mandatory; nonmodal predicates only describe the bound target. Recovery
retained qualified code bytes, ran focused offline contracts and preserved prior
source/runtime, main, frozen docs/receipts and consumed host ledgers. CI remains
disabled and activation ancestry is excluded. No native Windows rerun occurred.


## Pack v5 and public Root v4 outcome integration — 2026-10-03

The selected disabled Pack v5 source550d14fb passed run37156911118: real build,
self-test, one pack and full/portable/Setup embedded readback. Its upload contains
unsigned payload/source/provenance; generated package/installer bytes were not
retained in the artifact. See the [immutable Pack outcome](unsigned-product-approval/run-37156911118.json)
and [current pending acceptance](CLOUD_CHAIN_PENDING_20261003.md). Independent
artifact bytes/CRC/all-member readback and later billing readback remain open.
This success grants no installation, signing/intake, BUSINESS, consumer or release acceptance.

The separate [Root v4 observation](signing-owner-approval/run-37156983831.public.json)
shows the exact public CA confirmation with no consent. Native add did not return;
owned-child termination proves only process stop. Store mutation/absence, baseline
preservation, trust and cleanup remain unqualified. The safe public image and
closed result are retained without raw native identifiers. No Root implementation,
activation, trust change, key operation or native rerun is part of this integration.

## Public Root normal-path outcome integration — 2026-10-04

[Run37167446084 attempt1](signing-owner-approval/run-37167446084.public.json)
passed one 39-second Windows job on source308e01f9/tree736d54b0: exact public-CA
Add and owned-context Delete both returned success/error0; introduced absence,
complete baseline preservation, store closure and normal cleanup passed. Recovery
independently verified downloaded artifact bytes/CRC/five-member hashes, the
original 605-byte receipt, both 18-condition confirmations and terminal results.
Only the exact selected Root runtime/public CA bytes and disabled workflow were
integrated; later B/C/D repairs and the earlier failed v4 record remain intact.
The integration tree has no new native qualification. Raw native identities stay
out of public summaries and the regression fixture. All preparation gates remain
disabled/blank; v7 is consumed. Real signing/custody, publisher revocation, outside
runner trust, installation/upgrade, abrupt loss and release remain unqualified.
No new CI, activation, key or trust-store action occurred in this integration.

# Full Setup continuation preparation — 2026-10-09

From integration `a23d3983…`, `prep/full-setup-signing-import-20261009` prepares
the optional signed-inner-pack → unsigned Full Setup assembly → exact outer
signed-byte import path. The [review packet](signing-owner-approval/full-setup-import-20261009/README.md)
reuses the shipping Inno builder, extraction and wrapper native gates. All
execution/import/signing/promotion switches remain disabled; compiler distribution
and Windows extractor locks remain explicitly pending. Offline synthetic checks
and narrow interfaces do not qualify native Windows compile/extraction/signature,
activate wrapper signature production, change installed EXE-only Signing authority,
or complete full cloud acceptance. Existing progress/evidence above is retained.

The [Full Setup phase-order repair](signing-owner-approval/full-setup-import-20261009/phase-order-repair-20261009/README.md)
separates the fixed pre-pack input policy from the actual post-pack completion
seal/native result. The public API now checks both stages without predicting a
future UUID or changing the fixed policy SHA. The prior entry test's gap is
recorded; real public-API synthetic completion and replay/input negatives cover
the repaired path. Default authority and pending native/tool boundaries remain.

已在 `a23d3983…` 集成基点普通合并限定源码审查通过的 `84fb3470…`，无冲突、
实现与测试字节一致；[集成证据](signing-owner-approval/full-setup-import-20261009/integration-20261009/validation.json)
记录复用 48/46 检查及保留的基点内容，未重跑测试。此合并不增加 native 或完整
云链资格；独立 Windows 前置任务来源 `048f00a4…` 与其分支未修改、结果未外推。
