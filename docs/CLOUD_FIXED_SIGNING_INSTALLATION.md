# Fixed signing: owner installation package and minimal setup

**Current state: owner approved installation, both PATs with No expiration,
persistent PFX/password custody and the bounded acceptance batch.** Both PATs
remain revocable. Creation and secret entry belong to the owner's secure UI;
no private value is relayed by an agent. This package still keeps every execution
gate disabled until the reviewed installation and public bindings are ready.
It is not an enabled installation or native acceptance receipt. The current app
installation scope stays unchanged; Recovery preparation does not access Signing.

## Generate the reviewable package

Use the reviewed, clean CostFlow preparation checkout and the exact commit/tree
from its publication receipt. The output must be a new absolute directory whose
parent already exists, outside the checkout. Python 3.13 and Git are sufficient;
the generator uses only the standard library and local Git reads.

```text
python -I -B scripts/build_fixed_signing_installation.py --repo <ABSOLUTE_COSTFLOW_CHECKOUT> --source-commit <REVIEWED_40HEX_COMMIT> --source-tree <REVIEWED_40HEX_TREE> --output <NEW_ABSOLUTE_OUTPUT_DIRECTORY>
```

The output contains:

- `costflow-fixed-signing-disabled.zip`: 37 explicitly listed runtime files,
  including the disabled workflow, public CA/leaf and LF attributes. No product
  archive, owner credential, installer, test output or unrelated repository file.
- `installation-manifest.json` and `package-receipt.json`: exact source identity,
  every file's bytes/hash/mode, and archive hash. ZIP timestamps/order are fixed.
- `owner-setup-draft.json`: public names, permission recommendations and disabled
  authority template; all implementation, batch and approval bindings stay blank.
- `CLOUD_FIXED_SIGNING_INSTALLATION.md` and
  `CLOUD_FIXED_SIGNING_SOURCE_DEFAULTS.md`: these steps and verified source facts.

It refuses dirty/stale sources, enabled/bound authority, a changed workflow,
symlinks/junctions, missing/nonordinary files, an existing output or output in the checkout.
It performs no API call, Git mutation, extraction or installation. If writing is
interrupted, retain the partial directory for inspection and choose a new output;
there is no overwrite or cleanup mode.

## Owner setup under the received approval

| Setting | Exactly what the owner supplies |
| --- | --- |
| Code | The reviewed ZIP closure on Signing's discoverable default branch, preserving unrelated files; the final independently reviewed enabled installation commit/tree and new immutable `costflow-signing-fixed-v1` tag |
| A: controller | New fine-grained PAT, only `justintanghx/CostFlow-Signing`, Actions:write and automatic Metadata:read; Expiration **No expiration**; owner manually enters Recovery Network secret `COSTFLOW_FIXED_SIGNING_ACTIONS_TOKEN`, restricted to `api.github.com` |
| B: source reader | New fine-grained PAT, only `justintanghx/CostFlow`, Contents:read + Actions:read and automatic Metadata:read; Expiration **No expiration**; owner manually enters Signing Actions secret `COSTFLOW_FIXED_SOURCE_READ_TOKEN` |
| PFX | Owner manually enters Signing Actions secrets `COSTFLOW_SIGNING_LEAF_PFX_B64` and `COSTFLOW_SIGNING_LEAF_PFX_PASSWORD`; approved persistent custody until owner revocation/replacement |
| Four public variables | `COSTFLOW_FIXED_WORKFLOW_SHA`, `COSTFLOW_FIXED_AUTHORITY_JSON`, `COSTFLOW_FIXED_AUTHORITY_SHA256`, `COSTFLOW_FIXED_AUTHORIZATION_BATCH`, as detailed below |
| Existing controls | Standard `windows-2025`, one signing job/attempt, 30-minute signing timeout, same-batch duplicate probe within another 5 minutes, total 35 standard Windows minutes; USD 0, signed upload <=240 MiB, one-day artifacts; preserve retained history |

1. In the owner's already trusted local Git/`gh` client, verify the package hash,
   then extract to a fresh staging directory without overwrite. Compare every
   manifest file byte/hash before copying. In Signing, first read the existing
   default branch, tag, workflows, writers/apps/tokens and remaining free budget.
   If the fixed tag already points elsewhere, stop; never retarget it. Reconcile
   any existing `.gitattributes` explicitly rather than replacing unrelated rules.
   Stage only the listed closure; preserve existing Signing code and evidence.

2. Review the staged disabled installation. The package cannot be activated by a
   flag. Under the received installation approval, review the final enabled candidate:
   the workflow's literal `false &&` gate and all eight policy authorizations
   change together. Keep the checked-in authority draft disabled and readiness
   `native-pending`; public variables carry the approved packet. Publish only the
   agreed installation destination, then bind the tag and read back exact remote
   commit/tree/workflow bytes. CODE stays `9aaa38c...`; INTAKE stays `d32fc2f...`.
   Do not invoke the old publisher that writes main/activation refs.

3. Owner creates A/B at GitHub Settings → Developer settings → Personal access
   tokens → Fine-grained tokens. For each select resource owner `justintanghx`,
   **Only select repositories**, the single repository in the table, precisely
   those permissions, and **Expiration: No expiration** before Generate token.
   GitHub permits infinite lifetimes subject to account/organization/enterprise
   policy. If the option is unavailable or blocked, stop and report the policy
   restriction; do not substitute a classic token, broaden permissions or change
   policy. Owner revocation/replacement remains available. Account policy was not
   queried by Recovery; the owner creation form is the actual check.
   [GitHub token instructions](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens),
   [maximum lifetime policy](https://docs.github.com/en/organizations/managing-programmatic-access-to-your-organization/setting-a-personal-access-token-policy-for-your-organization).
   Enter A only in Recovery's Network secret UI with allowed host `api.github.com`.
   Enter B/PFX/password directly in Signing Settings → Secrets and variables →
   Actions → Repository secrets, using the exact names above, or the trusted
   local interactive `gh secret set NAME --repo justintanghx/CostFlow-Signing`.
   Never pass a private value with `--body`, in shell command text, chat, Git,
   an evidence file or an agent tool. Agent never relays these values. `gh`
   supports interactive secret entry and client-side encryption; see the
   [official CLI manual](https://cli.github.com/manual/gh_secret_set).
   Existing deleted secrets and revoked read token cannot be reused. The PFX
   is the owner-held 4540-byte object with SHA-256
   `1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69`;
   hash it locally, without transmitting its bytes or password to the agent.

4. Complete one public acceptance-only authority packet from the draft.
   `workflow_sha` and `implementation.commit/tree` identify the **final Signing
   installation**, not the CostFlow package source. `policy_sha256` identifies
   final enabled policy bytes. Owner fills explicit custody/confirmation/signing
   and eight authorization attestations, zero-spend and bounded approval hashes,
   and a new approved canonical 64-hex `authorization_batch`. Initial
   `execution_scope.artifacts` is exactly `["11285802911"]`; accepted receipt
   and implementation stay empty. All native qualification flags stay false.
   Set `COSTFLOW_FIXED_WORKFLOW_SHA` to that installed workflow commit,
   `COSTFLOW_FIXED_AUTHORITY_JSON` to the exact UTF-8 JSON bytes,
   `COSTFLOW_FIXED_AUTHORITY_SHA256` to their SHA-256, and
   `COSTFLOW_FIXED_AUTHORIZATION_BATCH` to the same batch. These are public;
   read them back byte-for-byte. Approval hashes record permission, not a pass.

5. Before a dispatch, read back that original artifact as unexpired with the
   exact producer/digest/source. Use the six fixed inputs; code/ref/commands are
   not selectable. Preserve old failed run `37183301604`; no rerun and no new
   product build/CI for the legacy exception. After one positive native signing
   and positive key/certificate/Root cleanup, require a **new dispatch** of the
   same batch/artifact to reject before PFX exposure. Failure or cancellation
   also consumes this pair. Do not advance to standing unless independently
   reviewed acceptance binds the same installed commit/tree.

The 35-minute total is the proposed two-run acceptance envelope, **not enforced
by this offline generator or the current 30-minute-per-run workflow**. Before
dispatch the authorized controller must enforce the aggregate budget and a
five-minute duplicate deadline, with cancellation and exact readback. A cancelled
or forced termination is not positive cleanup and blocks standing advancement.
Do not begin while those controls or free account capacity are unresolved.

## Code protection without a new paid plan

Use the repository's existing owner-only code-write boundary and trusted local
installation client. A receives no Contents/Workflows/Secrets/Variables/Admin
write; B and the job token are read-only. Owner verifies no other code writer or
code-writing app/token is admitted. Fixed Git/tag/workflow/implementation pins
and a clean checkout fail closed on drift. If other code writers exist, stop
until the owner can attest to the existing boundary; do not buy or assume a plan.

GitHub documents that private-repository branch protection and rulesets require
eligible paid plans; this proposal does not depend on them or add budget.
If available under the existing plan, they are additional controls. Without
server rules, tag immutability is an owner operating boundary, not a provider
guarantee or HSM. Actions:write still has repository-wide cancellation, deletion,
rerun and workflow-management powers; complete history cannot withstand its
deletion. Owner must accept that existing trusted-client limitation.
[Branch protection](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches),
[rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets).

The owner installation client alone uses the existing code/workflow and public
variable/secret configuration permissions. Those powers never transfer to A/B.
The source defaults are based on actual successful workflows, as recorded in
[SOURCE_DEFAULTS.md](CLOUD_FIXED_SIGNING_SOURCE_DEFAULTS.md). The v5 producer is
the original package basis; it is not a generic producer installation. New
sources need a separately reviewed generic producer and real existing CI at
their exact source SHA. No new CI job, broker, database or paid protection is added.
# Enabled owner-local candidate

The exact disabled carrier below remains the archival source package. The owner
has approved setup and bounded acceptance. The implementable enabled candidate,
default-Check installer, automatic public authority binding and 30+5-minute
controller are documented in [CLOUD_FIXED_SIGNING_OWNER_INSTALLER.md](CLOUD_FIXED_SIGNING_OWNER_INSTALLER.md).
Preparation and installation retain native-pending; only real Windows receipts
can qualify the installed implementation. CostFlow's own workflow/policy remain
disabled.
