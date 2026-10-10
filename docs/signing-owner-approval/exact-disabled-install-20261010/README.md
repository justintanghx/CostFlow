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

## Identity and registration closure

Producer preparation commit `7e628f5a8d036beeee997f8f3596d487ddab11ec`, tree
`fecfd6b37488d2ca11f9b782c9ab9e61fd7fb1d9`, still contains registered workflow
SHA `d3e98d7592a27397dc5303389e64e64a2fed9ad5924055cf66356dc6b232ecf7`.
Its **prepared V7 registration** is
`54cacb7bffc81dfb701e05364e852614a0d3882e03283e194ff3b4e5f8d7b737`.
These were independently read from CostFlow Git objects. They differ; 7e628f5a
cannot be substituted for an installed V7 producer commit/tag. Current CI bytes
at 4268ad54 independently match
`b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`.

Final producer registration/commit/tree/tag, next EXE Signing registration/tag,
separate derived Signing stage registration/tag, current product/Python/lock
and actual latest successful CI/producer/EXE artifacts remain pending. A
profile containing its own final source commit/tree creates a self-reference:
changing that tracked profile changes the commit it pins. The existing owner
supports the required separation: freeze code/workflow identities first, then
independently approve hash-bound external profiles. This tracked profile is a
disabled template and must not be filled/activated in-place as the final
source's own identity. No future tag or installation manifest was invented.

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
