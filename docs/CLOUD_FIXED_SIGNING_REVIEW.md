# Fixed entry source review and repairs

Review comprises Recovery's separate source pass over the
5b19a260f2497a819c8f73515d3f37ecc9ee525d candidate and a delegated independent
read-only fixed_entry_review agent, requested by the user's parallel-work steering.
The independent agent does not modify files or access Signing. C's separate
review and 499 tests are upstream reported evidence, with source and carrier
read only from CostFlow. Signing has not been accessed.

## Findings resolved in the prepared revision

| Finding | Consequence | Prepared repair |
| --- | --- | --- |
| Opaque failed native core and code/qualification conflation | An owner flag could be mistaken for a native pass; requiring a completed pass before the first run creates a qualification cycle | Byte-identical C046 safe diagnostics; tracked exact-source/helper native-pending snapshot; bounded two-artifact first acceptance; standing requires accepted same-implementation receipt |
| New workflow only queried its own history | Legacy used artifact could appear fresh in a new namespace | Public retired_artifacts snapshot rejects known consumed 11285802911 before API/native entry; retained same-artifact history remains mandatory |
| Early authority/history checks were deferred | Invalid authority or consumed artifact could proceed to download before rejection | Pure authority validation before any API read; complete history check before download; fresh checks before Root and publication remain |
| Adapter CLI swallowed the useful reason or risked generic exception disclosure | Failures could become opaque or leak input/error text | Bounded fixed FIXED_* reason_code only; unknown exception emits constant FIXED_ADAPTER_REJECTED |
| A positive native result alone was insufficient after diagnostic cleanup/write failure | Late or independent private cleanup failure could be missed by publication | Ordinary bounded clean diagnostic.json is required together with signature/native cleanup, Root and supervisor success; tampered/missing/oversized/symlink diagnostics reject |
| Minimal install closure omitted the shared preflight imported by cloud_signing_trust.py | Full checkout tests could hide a missing module on Signing | Added unchanged shared release_signing_preflight.py to the closure/source map; isolated import and Windows argument/path checks |
| Three shared closure files lacked LF attributes | Windows core.autocrlf=true changed bytes and source-map hashes | Narrow new scripts/.gitattributes rules for public observer/confirmation C# and cloud_windows_signature.py; actual Git checkout filters verify LF/hash preservation; native code unchanged |
| Old temporary source-reader name/token was proposed for persistent use | Revoked batch credential and new custody could be confused | New COSTFLOW_FIXED_SOURCE_READ_TOKEN name; explicit new reader and separate approval; current deleted secrets/revoked PAT reported accurately |

## Preserved boundaries and evidence

All 2107 tracked files in integration base 52f254da222cb58d91b6592fadcd108ae52c2813
remain byte-identical. Existing one-time workflow, approval, guards, native shared
C# code, canonical docs and frozen product code are not edited. Saved e7a82530,
runtime and main remain separate. Only new entry namespace, its tests and its
three preparation/review/owner documents change.

Source map pins C046 tree 6abc194937b65be8def157292f5686665e6c8a33 and intake
d32fc2f3047186a798e19dd55917cd991d84b211 / tree
5fab76fd24a9e5c7946c7515a20f1f27735dfb8a. Five native/module/profile files are
byte-identical to C; nine shared files unchanged; 42 generic native predicates
and three intake predicates retain exact source bodies. The preflight's only
function change adds the fixed tag to its closed owner-authority ref set.
Root wrapper only changes fixed route/bootstrap/history/delegate wiring;
exact ownership, C# handles, Root DER checks, positive cleanup, targeted Yes and
Windows protection predicates stay intact. Source/helper hashes are inspectable
in scripts/fixed_signing_runtime/source-map.json and
scripts/cloud_fixed_signing_core_readiness.json.

Dispatch has exactly six closed canonical data fields. Fixed repositories,
workflow, tag, literal signer/intake checkouts, owner actor/attempt, clean entry
commit/tree and static imports are not caller-selected. Full archives are data;
complete inventory/path/type/collision/CRC/hash/PE/source/recipe/SDK checks precede
private use. Only root CostFlow.exe can change. Secrets enter one native step;
its inherited private environment is cleared before observer/Python children.
No arbitrary command, URL, script path or downloaded program is executed.

C's first fixed rejection survives cleanup. Independent cleanup errors are
bounded and typed; failure evidence allowlists operations/types/codes/public
flags only. The always step handles missing trusted checkout/runtime safely and
uploads only its fixed <=32 KiB diagnostic ZIP on failure/cancellation. Signed
payload upload separately requires successful full publication validation.
The tracked native snapshot remains false: real run 37183301604 failed with zero
artifacts and unknown exact cause. No product/native/abrupt/release acceptance
is inferred from pure tests, synthetic PowerShell PFX checks or source equality.

Focused tests exercise real small archives and CLI/approval derivation, preserved
SDK/PE predicates, consumption and source-data tampering, acceptance/standing
scope, truthful native-result consistency, owned cleanup rejection, and actual
PowerShell synthetic PFX failure diagnostics. Joint regression includes existing
ownership, trust, Root/observer/supervisor, transport, source and release-verifier
contracts. Final JUnit/logs, parse/compile/Ruff/docs checks and exact remote
head/tree/no-CI readback are recorded in the external final source receipt.
The independent fixed_entry_review agent confirmed zero remaining source
blockers after both reproduced install/Windows byte issues were repaired.
Joint regression passed; actual native route qualification remains pending.
Hosted Windows native acceptance and owner installation/custody remain pending.

## Publication and access scope

Normal no-force publication is authorized only to
cloud/fixed-signing-entry-preparation-20261004 in CostFlow. The source workflow
has workflow_dispatch only and a literal false job. Existing push filters do not
match the new branch; none has create/delete triggers. The final commit also
uses [skip ci]; no pull request is created. Existing workflow files are not
edited to suppress CI. Remote head/tree and zero Actions runs are read back after
publication. [GitHub skip instructions](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/skip-workflow-runs).

Controller Actions:write is repository-wide, with cancellation/rerun/deletion
and other-workflow powers. Endpoint/host choices do not reduce that provider
permission. Complete retained history fails closed at 1000 and cannot survive
malicious history deletion. Owner/client access and current Signing settings
require owner review, not an invented restricted-repository inventory. The
single conditional proposal is CLOUD_FIXED_SIGNING_OWNER_CONFIRMATION.md;
this source review does not install, activate, grant access or create credentials.
Ordinary local evidence is retained seven days under the repository storage rule.
