# Exact-source disabled next Signing preparation

This review patch targets the original files at Signing V7 commit
`4c39068ff2e5691da20cebba5f959406b87b088d`. It is kept in CostFlow, based on
reviewed owner commit `4268ad541802060756a2989e4da46fb5d2c16357`, tree
`fbf48495b96e2463ae8dbb5c0d1fc2836486ce5a`. It is **not installed or activated**.
No Signing repository write/read through its unauthorized connector, Variables,
Secrets/PFX, Actions, certificate-store operation, tag, PR or release occurred.
The main author owns QA-v10; no QA workflow is added here.
The parent's default-main observation `181cc07` is not this patch's base.
Application to another Signing tree requires its exact-byte reconciliation by
the authorized maintainer; this task does not claim a current-main installation.

## Actual source proof

The parent's official immutable ZIP has 176680 bytes, reported SHA256
`764c350e47f16809a511936191662279eb4d90d9ec8febd7c61c5a9055611f41` and
commit comment `4c39068ff2e5691da20cebba5f959406b87b088d`. This consumer's
supported Library materialization and one consumer-local retry failed. Those
original failures remain preserved; **this consumer did not download or hash
the complete ZIP**.

Instead, the parent supplied the exact 41-file path/byte-count/SHA256 manifest
computed from that original archive through the task-message channel. All 39
existing local text files matched those original bytes. Both PUBLIC DER task
capsules decoded to their exact sizes/hashes; neither was executed or imported.
There were no HTML-entity corrections and no missing/mismatched files. The
41 specific file bytes are verified; archive identity/tree provenance remains
parent-attested. This supersedes the earlier binary-byte limitation without
rewriting or relabelling the historical download failures or V7 evidence.

## Concrete candidate changes

`disabled-next-install.patch` changes eight original files and adds two files.
The retained seven-file V8 EXE proposal is applied with zero fuzz: exact V7
producer registration template, current CI, V8 ref substitutions and disabled
execution policy/job. EXE targets remain `CostFlow.exe` only. Latest/same-source,
attempt1, all six jobs, original artifacts/receipts/time/subject/size/history and
cleanup predicates retain their existing contracts. No Setup/stub target is
added to this EXE contract.

Actual V7 source `execution_enabled` and all eight `authorizations` are **true**.
They become false only in the new candidate. The old disabled standalone
approval additionally contains true `custody.approved`, `signing.approved` and
`confirmation.approved`; these three execution approvals also become false in
the candidate. `true-flags-audit.json` lists every true JSON field and its
classification. Required timestamp/safety protections and historical factual
assertions retain their meaning; they supply no candidate authority. V7's
current runtime Variables/Secrets were never inspected and are not inferred.

The new Signing workflow is the existing disabled derived-owner workflow from
4268ad54, with its CostFlow code checkout fixed to that exact reviewed commit.
Its sole job remains literal `${{ false }}` and its permissions are read only.
It introduces no credential wiring or secret name. Cross-repository checkout,
existing custody integration and external approval materialization remain
explicit pending items; the workflow cannot be presented as runnable delivery.

The new `docs/derived-package-owner/profile.disabled.json` binds all 25 real
4268ad54 code hashes but keeps every authority flag false. Producer installed
commit/tree/ref, Signing root/stage identities and product identity stay blank.
The prepared V7 workflow SHA and verified public CA bytes/hash are recorded;
absolute tools/CA location and custody are not fabricated. `sourcehash.json`
contains exact before/after hashes, the owner/producer/CI proof, patch hash and
actual pending items. Thirty-three original files, including both DERs, all
native private/helper/C# custody code, core-readiness and historical source-map,
remain byte identical.

The unchanged standalone prepared workflow still references the historical
approval hash; it is already literal false and is not a new activation route.
Its old hash/native receipts/source-map are historical evidence only and must
not be claimed as qualification for this candidate. A new reviewed installation
manifest/authority/profile must bind the final candidate before any activation.

## Installation dependency order

Producer preparation commit `7e628f5a8d036beeee997f8f3596d487ddab11ec`, tree
`fecfd6b37488d2ca11f9b782c9ab9e61fd7fb1d9`, still contains registered workflow
SHA `d3e98d7592a27397dc5303389e64e64a2fed9ad5924055cf66356dc6b232ecf7`.
Its **prepared V7 registration** is
`54cacb7bffc81dfb701e05364e852614a0d3882e03283e194ff3b4e5f8d7b737`.
These were independently read from CostFlow Git objects. They differ; 7e628f5a
cannot be substituted for an installed V7 producer commit/tag. Current CI bytes
at 4268ad54 independently match
`b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`.

The exact disabled patch was frozen in **CostFlow review commit**
`a5d24cdc141f8c2bf0c8ecc03e649cc9c60e2456`, tree
`8ed31add73093ff97e3272f46aa7be155d97d80b`. That is not a Signing installation
commit. Its 16647-byte patch SHA256 remains
`8c5dcf835aef93bcf5decf83c368f6536c97193c6f208262cfa685aaf8a70896`.
The parent independently reports applying this exact patch to its original
official V7 ZIP with zero fuzz, no offsets/rejects/failures, all ten changed
hashes and all 33 unchanged hashes matching. This closes application proof for
**4c39068 only**, not the parent's observed default-main `181cc07`. This consumer
still makes no full-archive download/hash claim.

A [separate inert producer-registration successor](producer-registration-disabled/README.md)
now prepares the missing literal-false gate and the two downstream hash updates.
The original a5d24cdc patch and its application proof remain unchanged; this
new successor still supplies no installed P/S identity.

**Installable review bytes:** the exact disabled patch against 4c39068, and the
4268ad54 owner code with its 25 verified hashes. **Blocked:** an installed V7
producer identity and any runnable Signing/derived/QA chain. The following
order describes future separate review dependencies; no step is executed here.

| Order | Concrete dependency | Known now | Required before the next dependency |
|---|---|---|---|
| 1 | Keep the reviewed owner and exact Signing base immutable. | Owner 4268ad54/tree fbf48495; V7 base 4c39068/tree d0fefbe9; a5d24cdc patch and ten resulting file hashes. | The authorized Signing maintainer must choose the exact target tree. Current-main 181cc07 needs its own byte reconciliation. |
| 2 | Review final producer registration and policy, then freeze producer commit/tree `P` and workflow hash `H_P`. | 7e628f5a has V6 registration d3e98d75. The outside-workflow V7 proposal is 54cacb7b, with disabled policy and four false authorizations. | **54cacb7b uses an executable conditional job, not literal false.** It is not ready for installation under this task's disabled-job condition. A reviewed false-job variant changes `H_P`; a later active policy/registration changes the producer commit/tree again. No installed P/tag is supplied. |
| 3 | Assemble final disabled EXE and derived Signing sources, then freeze Signing commit/tree `S` and both workflow hashes. | The EXE candidate accepts CI b1a8ce43 and H_P=54cacb7b but keeps `producer_policy.code_commit` blank. The derived workflow is 2053 bytes/SHA bc81b263 and checks out owner 4268ad54. | Bind the actual P/H_P in the next reviewed EXE policy and derived template; retain every false gate. If step 2 changes H_P, refresh both bindings and affected tests before freezing S. The two workflows may share one S; no extra repository or stage implementation is needed. S/tree and installed workflow identities remain unresolved. |
| 4 | Independently review fixed refs and installation records for the frozen sources. | Producer V7 and Signing V8 names are proposals only; no new refs were created/read as installed. | Authorized maintainer readback must prove each fixed ref points to the already frozen P or S and that registered workflow bytes match. Ref names alone prove nothing. Do not use preparation commits or historical source-map/native receipts as installation identities. |
| 5 | Bind final identities in separately approved external profiles, after source freeze. | Producer authority consumes an external implementation commit/tree plus canonical policy/workflow hashes. The owner requires `$RUNNER_TEMP/costflow-derived-approval/profile.json` outside its source tree. | External derived profile binds P, EXE root and derived workflow identities at S, owner 4268ad54, and the accepted product/source/lock/tool/custody descriptors. Existing read/custody integration and materialization remain pending. All tracked templates stay false and incomplete. No Variables/credentials are read or changed here. |
| 6 | Obtain real ordered runtime evidence, then use the main author's QA workflow and separate QA approval. | Six-job CI definition is known; no actual CI/build/EXE/completed-package/QA acceptance is supplied by this task. | Accepted product identity and latest same-source attempt1/all-six-job CI precede producer artifacts; original producer precedes EXE; original EXE precedes derived package. QA trust approval binds that actual package/profile plus its independent QA workflow/ref/run/account SID. QA-v10 installation belongs to the main author. Native rehearsal and activation remain blocked. |

There is no source-commit cycle in this order. Producer's 15 code pins exclude
its policy and workflow; its external authority supplies the final P/tree and
the **canonical** policy hash after source freeze. The producer checks out
`github.workflow_sha`, rather than a literal of its own future commit. Its
current false policy is 2868 bytes/raw SHA256
`1e68601e71a412900ed0e5cf3d173dd8e1fb592bdc7e9dbc1f19275cfdd4f16c`;
the canonical JSON is 2867 bytes/SHA256
`9afd08495793d2c47d7704ad0049abeecf1ab79fd9fceb83b13f945617e2cbc8`.
These are disabled preparation identities, not active authority values.

The EXE policy's producer commit belongs to the already frozen P, not its own
Signing source. The derived workflow pins the already frozen owner 4268ad54;
the owner's 25 code pins exclude its active external profile. Its tracked
disabled profile therefore remains a template with blank root/stage identities.
Filling S/tree into a profile tracked inside S would create the self-reference
that the existing external-profile mechanism avoids. Fixed tags point to
already frozen commits externally. Actual CI/run/package IDs and independent
QA approval are later runtime evidence, not values that require a source tree
to contain its own future commit. Historical v1 `FROZEN_INSTALLATION.json` and
old handoff bindings are not V7 identities.

Any later change to a registered job, enabled policy, ref literal or pinned code
creates a new source identity. Review and rebind **producer first, then EXE and
derived Signing sources, then external profiles and QA evidence**; never reuse
a disabled source hash as proof of the subsequently enabled bytes. This task
does not create those active sources, fixed refs, profiles or approvals.

Existing credentials and signer target scope remain unchanged. Three-role
custody/temporary Root approval, public tool/compiler/extractor qualification,
physical Windows process/key/certificate/Root cancellation/cleanup, completed
package and independent QA-v10/QA-trust acceptance are separate remaining gates.
Installer wrapper **real signing qualification and activation remain absent**;
this preparation is not a complete operational signing chain or cloud delivery.

## Offline evidence

The existing 39 EXE/source/CI/replay/target rejection contracts are reused directly,
with four additional disabled-installation checks: execution approval revocation,
one disabled owner job, real owner pins with pending registration and actual
public controller rejection before native work. Final result: **43 passed**, no
failure/error/skip. Test API/native/product data remain explicit inert fixtures.
No new test framework or operational Windows proof is introduced.

Run with the exact 41-file reference and fixed producer checkout:

```bash
COSTFLOW_SIGNING_TEXT_REFERENCE=<verified-41-file-reference> \
COSTFLOW_PRODUCER_TEXT_REFERENCE=<7e628f5a-checkout> \
PYTHONDONTWRITEBYTECODE=1 <canonical-python> -I -B -m pytest -q -p no:cacheprovider \
  docs/signing-owner-approval/exact-disabled-install-20261010/test_exact_install_contract.py
```

Canonical Start passed as `verified_existing`, helper status passed and doctor
success, with Python 3.13.7/113 locked requirements. It does not prove platform
injection or reusable environment inheritance. No application code changed;
product/PG/native installation gates are not claimed by these offline contracts.
Ordinary local reference/test output expires after seven days.

A [separate owner-source overlay](owner-source-71a3d52c/README.md) now binds
published 71a3d52c/tree 26914ff1 after all 25 source pins were independently
verified. It updates two code hashes and their necessary commit/tree/checkout
references after the accepted producer overlay. Historical a5d24cdc/4268ad54
evidence stays unchanged; actual installed producer/Signing/native authority
remains pending. This is the current disabled source reconciliation.
