# Inert producer V7 registration successor

This separate preparation repairs the executable job condition in the exact
7336-byte V7 proposal from producer commit `7e628f5a8d036beeee997f8f3596d487ddab11ec`, tree
`fecfd6b37488d2ca11f9b782c9ab9e61fd7fb1d9`. It adds one line, `false &&`, before the unchanged original
repository/event/actor/attempt1/fixed-ref/workflow-SHA eligibility expression.
Permissions, inputs, concurrency, steps, source/CI/artifact checks and limits are
byte identical. It is outside `.github/workflows`; nothing was installed.

The candidate is 7351 bytes, SHA256 `e53066c044c9c817c921098c24c2a53c12df32a32efa777cfae6e9c2bf8d7a39`. The original proposal
SHA256 `54cacb7bffc81dfb701e05364e852614a0d3882e03283e194ff3b4e5f8d7b737` and actually registered V6 bytes remain unchanged.
The producer's disabled policy and all four authorizations remain false; its
15 code pins exclude the workflow and policy, so no code-pin regeneration or
commit self-reference is required. Raw/canonical policy hashes are unchanged.

`producer-registration.disabled.patch` targets only
`docs/generic-producer/registration-v7.prepared.yml` at 7e628f5a. The candidate file is also supplied for direct
byte review. Any future installation destination is the existing producer
workflow path, subject to separate registration/fixed-identity review.

The accepted 16647-byte a5d24cdc Signing patch stays exactly unchanged, SHA256
`8c5dcf835aef93bcf5decf83c368f6536c97193c6f208262cfa685aaf8a70896`. Apply `signing-binding.disabled.overlay.patch` separately
**after** that accepted patch over exact Signing 4c39068 files. This overlay
changes only two JSON hash values: EXE `producer_policy.workflow_sha256` and
derived `producer.workflow_sha256`, from the original 54cacb7b proposal to the
new disabled candidate hash. Combining the new producer bytes with either old
binding correctly fails. This overlay is not proof against current main 181cc07.

All EXE execution/authorization flags and all derived authority flags remain
false. EXE signing targets remain `CostFlow.exe` only. No Setup/stub target,
credential, permission or QA workflow is added. Installed producer/Signing
commit/tree/ref and actual source/CI/run/artifact evidence remain pending.
Future identities must be frozen first and then bound externally; the new
sourcehash records only already existing commits, never its own future commit.
Removing the false gate later changes workflow bytes again and requires a new
producer-to-Signing-to-external-profile review before any activation.

The retained EXE/source/CI/replay/extra-target contracts are reused with the new
workflow bytes, plus focused checks for exact patch application, preservation
of eligibility/permissions, rejection of old 54cacb7b bytes and disabled entry.
These cloud offline checks grant no native, wrapper signing or QA qualification.

Owner commit 4268ad54 and its 25 code pins remain the exact reviewed reference,
not the final installation identity. The main author reports an uncommitted QA
controller delta under independent review. No speculative pin is imported here;
changed controller pins must be reconciled once after its final source is reviewed
and committed. That review is independent of this registration/hash repair.
