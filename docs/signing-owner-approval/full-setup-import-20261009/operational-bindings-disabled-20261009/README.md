# Operational reader bindings and signer gap — disabled preparation

The Windows public-reader CLI now supplies the retained `owned_command`
Windows Job owner. All three commands share one 360-second deadline, with
120-second command caps; final inventory work must finish within that original
deadline too. Job exit, process-tree cleanup, output limits and timeout/deadline
failure reject. The existing environment allowlist passes only ordinary Windows
process prerequisites. No second process-owner or deadline framework was added.
Linux keeps its existing runner and `timestamps none`; Windows uses UTC and the
safe separator parser prepared at the base.

This branch starts at exact `b65ff6514df77b6d080ae5a115c17207464b0213`, tree
`c0d5ab60e8f218652a693256646aa005ac97bd97`. Its existing branch and Library
version remain available for independent review. This successor is separate;
there is no integration merge or rewrite of the reviewed source.

The direct Windows reader now checks every adjacent tool-distribution member
before commands and after the final payload readback. Its CLI therefore uses
the same complete distribution expected by the Full Setup controller, which
continues to pass its own bounded runner. Both complete payload size/hash
readbacks and final tool/installer rechecks remain. Neither callback invokes
Setup, an extracted program, signing or publishing.

The operational extractor lock now contains the exact fixed 2,241,051-byte
reader, SHA-256
`666bbba852b5428e1d2dc502c48cc9df96cade556271dca349f3fcc6115985d3`, all 11
adjacent public distribution members and `6.4.0.1 (unicode)`. The compiler's
existing exact 93-member/15,548,807-byte inventory is unchanged. Both distributions
were reread from their existing source bytes without executing them. The
operational `ready`, `enabled`, `windows_qualified`, signing and installer
execution flags remain false. Metadata distinguishes the successful public
tool/probe diagnostic from this unvalidated operational consumer. All 29
diagnostic input pins and its workflow input hash were refreshed; no dispatch
or workflow authority change was made. The operational reader and Full Setup
tool preflight now require `enabled` as well as readiness; a false enable flag
rejects even when readiness is modeled true. Only explicit test doubles enable
their synthetic locks.

The fixed native diagnostic at `4f4aec62`, run `38000991945`, is supporting
tool evidence only. Its original Library identity is
`libfile_c95d7cd989f88191a38f356fe84bad85`, version 0, 1,867 bytes, SHA-256
`2401f2b3d9f50dce5e21f8c3564bd873f8cce87305e8c1e8cdec307d25afefbb`.
The coordinator verified its report and independent GitHub metadata was
retained. Prior consumer download and one supported retry failed; this task
did not reconstruct or reread missing report bytes. That evidence limitation
does not alter the byte identities already read locally.

## Signer implementation boundary

Inspection of all 39 unchanged non-secret Signing reference text files shows
no approved wrapper signer entry point. Fixed `verify_bytes`, native
`verify_input` and readback scope require `sign_targets == ["CostFlow.exe"]`;
the normalized native input also constructs that exact single target. The
V8 rebind preserves this limit. The older prepared engine loops over approved
targets, but its input requires a product build containing `CostFlow.exe`; it
is not a wrapper-specific approved intake. Renaming a wrapper to `CostFlow.exe`
or inventing its product-build receipt would defeat these source contracts.

The packing checkpoint instead consumes an existing signed file plus an exact
`costflow.wrapper_signed_result.v1`: source, role, unsigned/signed bytes,
dependency, successful native codes and owned cleanup. It then checks PE
content, native signature and the live controller event. It does not produce
the signature or signer receipt. Current approved integration therefore cannot
be wired for wrappers within the unchanged EXE-only authority. No dummy signer,
secret-bearing callback or fabricated success receipt was added.

The [concrete smallest successor](signer-gap-audit.disabled.json) is a separate
disabled wrapper contract and adapter around the preserved native key-owner
and timestamp/cleanup engine:

1. Bind one literal wrapper role and path, source/CI/producer artifact identity,
   unsigned bytes and stage dependency at the official `signTemplate` checkpoint
   or Full Setup compile boundary. Preserve latest/same-source/attempt1,
   anti-replay and original-artifact checks; arbitrary PE target lists reject.
2. Add a distinct immutable wrapper intake/profile in the fixed producer/native
   adapter. Its exact target must remain separate from the unchanged CostFlow.exe
   standing route. Reuse native ownership and bounded timestamp retries rather
   than creating a second credential/signing implementation.
3. Produce the existing wrapper-result schema only from actual signed-byte,
   signature, timestamp and captured-owner cleanup results. Bind an outer
   authenticated producer artifact to those exact receipt bytes, source, role,
   dependency and current stage; do not copy synthetic cleanup into a receipt.
4. Exercise the existing import/controller functions with fixture contracts,
   then separately qualify real native signer and consumer paths. Writing and
   fixture-testing disabled code need no credentials; granting wrapper target
   scope, filling real signer receipts and executing it require separate explicit
   signing authority and an accessible reviewed signer source.

No installed Signing repository, tag, policy, credential or permissions were
changed or accessed through the GitHub connector. This task only reads the
existing non-secret reference. Wrapper/stub signature production remains
unimplemented and unactivated; an EXE-only rebind or a tool diagnostic is not
the complete signing chain.

## Offline verification and remaining acceptance

386 consumer tests passed, including all three CLI commands under one deadline,
post-command/final-readback expiry, output/exit/cleanup refusals, disabled-lock
refusal before commands, adjacent member drift before and after readback, and
retained Full Setup/signature/source/replay/extra-target contracts. Forty-two
retained signer tests passed, including the three actual stub/Setup/Full Setup
names rejected with a rehashed manifest. All fixtures remain explicit models.
Initial deadline exception mapping failed one test; it was repaired and that
original JUnit is preserved outside Git. Ruff, AST, JSON/YAML, all input pins and
exact fixed distribution readbacks passed. No product code or generated product
documentation changed; no full product or native integration gate ran.

The CLI runner and null operational lock values are now closed in prepared
source. Remaining actual implementation work is the wrapper producer contract
and receipt adapter described above. Readiness still needs native qualification
of the changed CLI and Full Setup consumers, real unsigned/signed/final current
payloads, signature/dependency/invocation bindings and process/file cleanup.
The blank real checkpoint and absent real signer receipt remain pending;
neither is filled from fixtures. Installation, upgrade, publication and the
full cloud/signing chain remain unaccepted. All operational authority remains
disabled, with no Actions dispatch, signing, production operation or integration merge.
