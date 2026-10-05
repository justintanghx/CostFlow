# Producer v2 and Signing v5 preparation for cleanup CI

This new offline packet binds both sides to CI workflow SHA-256
`c32cbfbd5249841e9cf5745206c64e8e8ce2f978f08dd7c7f1e76937de678791`.
It supersedes the uninstalled `control-rebind-v5-ci-topology-20261005` proposal
for this CI digest. Every earlier packet remains unchanged. No producer or
Signing tag, public variable, registration, Secret, grant or dispatch was changed.
Checked-out producer/signing workflows and policies remain disabled. Enabled
archive bytes are proposals requiring a later explicit owner installation.

The product preparation is `a3bcc27fd2af165a055a907b8ca8ecd402881a83`, tree
`98efe9b28e8f6d45b818c4ef9b269b72d6de0a2d`. The subsequent manual diagnostic
log-layout preparation retains the same CI bytes. Run 37310094860 failed before
PostgreSQL started; native PostgreSQL cleanup qualification and the full product
gate remain false. Neither this packet nor its offline tests reclassifies that
run or repeats the two previously passing product cases.

Both sides require all six successful CI jobs: `windows-a`, `windows-b`,
`windows-c`, `postgres-server`, `postgres-publication`, `postgres-coverage`.
The producer's actual source proof rejects the earlier six-job CI bytes as well
as every missing required job. Collection totals require a fresh read on the
eventual final product candidate; this packet does not assert a new total.

Exact proposal pins:

| Object | Identity or SHA-256 |
| --- | --- |
| Manifest | `c86732cdd51ffa7605903eb23f2eda85e8d39e0a08be75f49da0bb9adb6cc368` |
| Producer ref | `costflow-unsigned-generic-v2` |
| Producer commit | `d11ae3c2c28b5d3173ae2e70432124d7c9c96c5b` |
| Producer tree | `c1f8ad5e2b8d4e00c24b66ae0bdc2882265b3ee6` |
| Producer workflow | `620cca3103386c8616e56185ef5f9a1be5d9ef901cde24989890cce6d494d747` |
| Producer canonical policy | `4bd84f56f1fdfdfa574b323403bf4b39fd0c9f8437c227f0d09a4688d4c07c7e` |
| Producer raw policy | `42a3a143913919e059e9dec3bd479ea2f7a2f7d6cabbbe085c627a1fa940a751` |
| Producer object pack | `30c2ae8f8800b0b24c27ffcfbb1a2c2be667d75f0ce6cb8c4a8801ccee3c3f10` |
| Producer overlay ZIP | `69ed10c7e329a6fbc678e419f3aa70b553a1ed4ac8eed3064717d1173d6230a6` |
| Signing ref | `costflow-signing-fixed-v5` |
| Signing workflow | `d2739f884873f3a7b7a5e271f174b5c632dae7b0666dd3f65fe35bc2a8fb0db6` |
| Signing policy | `97c3eae35787e9947336e12eae3751002d2f00faa75a1218c33b8ed35edbeb7f` |
| Signing complete 37-file ZIP | `6c7ab68bd2edf4b1e5b8d40639f5476becd8ced07688ae34c0951d819a1b3bc7` |

Actual Signing commit/tree remain pending a complete fresh owner baseline.
The eight focused checks passed with zero failures, errors or skips, including
actual PowerShell workflow bodies and producer, receiver and owner helper paths.
CI, network, SDK, PFX, Root and signing observations in those tests are explicit
offline models. The earlier full-scale transport receipt remains historical;
it was not rerun for this packet. `validation.json` lists each frozen file hash.

## Executable owner handoff

Use a clean checkout of this preparation branch and an existing authorized
owner `gh` session or the parent's already-authorized native owner tools.
Recovery's GitHub App excludes `CostFlow-Signing` and must never be used there.
Read complete current state before any authorized write. A partial earlier v4
read, an inspection-only snapshot or an old authority string is insufficient.

1. Read private repository identity, main/tree, all 37 original Git blobs,
   registrations/manual triggers, four public-variable strings, required Secret
   names only, historical v1-v4 tags, absent v5 tag and all five active run states:

   ```bash
   python scripts/install_fixed_signing_entry.py --mode RebindRead \
     --output /owner/private/cleanup-ci-v5-baseline
   ```

2. Generate the immutable plan offline using that actual baseline and fresh
   billing/capacity evidence. The owner must freshly verify the batch's actual
   ledger state and approval scope for this exact CI/policy/manifest binding.
   Batch `d7a3afb348bc13a969d52fc81bb55073db87538d0c84e4a49a7d58d09d558053`
   was last owner-reported reserved. Recovery has no independent ledger readback
   or actual Signing run proving its consumption; PR/CI usage and an offline
   preparation plan do not establish Signing batch consumption. Preserve that
   reservation and history; neither retire nor reuse it automatically.
   The historical consumed batch is
   `316ecbe0fb56c7bfb89b7d62426400053f3738ca04b25324181cb83cc9a05e81`,
   according to the parent's 07:57:39 owner baseline. Its public authority string
   SHA-256 is `064dc641f79595f8811d08833627c0ecf588dbb4550847af3b2c03ab8493da17`.
   That historical authority is not a current execution baseline. A fresh owner
   read and approval-scope check must decide whether the reserved d7 batch can
   bind this preparation or a different approved batch is necessary. Planning
   here makes no ledger/reservation change and does not authorize dispatch.

   ```bash
   python scripts/install_fixed_signing_entry.py --mode RebindPlan \
     --package /owner/source/docs/control-rebind-v5-cleanup-ci-20261005 \
     --manifest-sha256 c86732cdd51ffa7605903eb23f2eda85e8d39e0a08be75f49da0bb9adb6cc368 \
     --baseline /owner/private/cleanup-ci-v5-baseline/baseline.json \
     --baseline-sha256 "$costflow_baseline_sha256" \
     --baseline-archive /owner/private/cleanup-ci-v5-baseline/owner-baseline37.zip \
     --authorization-batch "$costflow_fresh_approved_batch" \
     --billing-evidence-sha256 "$costflow_fresh_billing_sha256" \
     --owner-available-weighted-minutes "$costflow_available_weighted_units" \
     --output /owner/private/cleanup-ci-v5-plan
   ```

   Required reservation stays 420 weighted units: full CI 270, producer 80,
   Signing 70. Count these already-held allocations once; keep unrelated held
   runs and diagnostics. Neither the old budget snapshot nor this preparation
   renews dispatch authority. Hash the resulting saved plan independently.

3. For Signing, `RebindRequests` with the package, manifest and plan hashes
   exports the exact 40 Git request bodies offline. Explicit `RebindTag` uses
   the same inputs plus an output path and performs guarded owner installation
   only when later authorized. Preserve Signing main, unrelated full-tree
   entries, existing registrations and historical tags. Stop on any uncertainty.

4. For the producer, verify/import the saved pack in an ordinary authorized
   clone and push only the absent v2 tag without force. Alternatively,
   `producer-installation-requests.json` supplies eight exact native Git API
   bodies: five blobs, one base-preserving tree, one deterministic commit,
   then the absent tag. Verify each returned identity and final bytes, preserving
   producer v1 and main. This file is an offline proposal; do not execute it as
   an unconditional batch. Its commit date/name/message reproduce the exact
   saved `producer.commit.raw`. Read the existing public variable
   `COSTFLOW_GENERIC_PRODUCER_AUTHORITY_JSON` first. When later authorized,
   PATCH `/repos/justintanghx/CostFlow/actions/variables/COSTFLOW_GENERIC_PRODUCER_AUTHORITY_JSON`
   with `name` equal to that existing name and `value` equal to the exact UTF-8
   string in the fresh plan's adjacent `producer-authority.json`. It represents
   that saved plan's `producer_authority`. Read back the exact variable string
   and producer tag/workflow/policy/control hashes. Do not alter Secrets.

5. After a separately authorized full product CI passes on the exact final
   candidate with all six jobs, and after fresh authority/billing readback,
   dispatch producer v2 once only when authorized. Read its actual original
   artifact ID and all six request identities. The current packet has no real
   unsigned artifact and cannot substitute model IDs or expired artifacts.

6. `RebindAuthority` takes this package, the saved plan and its hash, an output
   directory and the actual artifact ID. It preserves the saved Signing identity
   and existing approved custody/confirmation. Then `RebindRequests` with
   `--authority-directory` and exact `--variables-sha256` exports the four later
   public-variable PATCH bodies. Explicit `RebindVariables` performs those
   guarded writes only when authorized, in workflow hash/batch/authority/hash-last
   order, with exact 37-file candidate and variable readback. Public-variable
   updates are non-atomic: stop on uncertainty; never retry or rewrite tags.

7. Complete actual runtime/controller/shared-preflight checks, owner budget,
   exact artifact and all authority readbacks before a separately authorized
   single Signing dispatch. There is no Signing execution authorization here.
   `RebindRead --inspect-existing-v5` is read-only recovery after an uncertain
   write; its inspection output is deliberately ineligible for installation.

To reproduce this packet offline, use `RebindPackage --repo <clean source>` with
`--ci-workflow-sha256 c32cbfbd5249841e9cf5745206c64e8e8ce2f978f08dd7c7f1e76937de678791`
and a new output directory. Omitting that argument reproduces the historical
417acbb1 packet. This explicit choice never relaxes an actual source-proof gate.
