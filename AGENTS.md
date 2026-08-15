# AGENTS.md — CostFlow product-development contract

This is the binding repository contract for humans and AI agents. Its purpose is
to protect product behavior, data, users, and release safety without turning
development into a test-framework or receipt-framework project.

The architecture and operating reference is
[`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md).

## 0. Authority and safety

1. **Do not guess business semantics.** Ask before choosing among plausible
   authority, overwrite, permission, identity, import, or synchronization rules.
   Ordinary implementation details that follow an already approved contract do
   not require repeated approval.
2. Preserve user files and dirty worktrees. Never use `git clean`,
   `git reset --hard`, checkout-based discarding, or broad recursive deletion.
3. Never redefine `HOME`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `TEMP`,
   `TMP`, or `CODEX_HOME` for cleanup. Resolve and verify every destructive
   target as a task-owned disposable child before acting.
4. Never print, persist, or place secrets in command lines, receipts, logs, or
   test output. Production writes, migrations, signing, uploads, firewall
   changes, promotion, and rollback require explicit authority and a readable
   recovery path.
5. Verify the requested workspace, branch/commit, tree, and existing dirty set
   before edits. Do not automatically switch, merge, or refresh a dirty/ahead/
   diverged handoff. A clean task may create the user-approved branch from the
   approved base.
6. Historical plans, failures, receipts, and release evidence are immutable
   history. They do not retain future execution authority after supersession.

## 1. Product boundaries

- Keep `CostFlow.py` and `costflow/app/bootstrap.py` thin launch/wiring layers.
- Put pure logic in focused `costflow/` domain or service modules; reusable Qt
  UI in `costflow/views/`; MainWindow orchestration in the matching
  `costflow/app/controllers/` mixin; long-running work in `costflow/workers/`;
  browser/network integration in `costflow/integrations/`.
- Resolve filesystem locations through `costflow/paths.py`.
- `costflow` must never import the `CostFlow.py` launcher.
- **Never edit**
  `costflow/integrations/legacy_lark_ramp_transformer.py`. It is a frozen
  byte-for-byte business transformer. Put integration changes in adapters and
  orchestration around it.
- Do not move browser credentials or user browser profiles into Business API,
  Admin, worker, or AI services.

## 2. First-principles implementation

1. Define the user path and expected business terminal before changing a bug:
   entry point, scope/row, authoritative persistence, repaint, cross-client or
   import effect, and observable failure behavior.
2. Fix the narrowest shared root cause. Do not patch each visible view or dialog
   independently when a shared data, presentation, session, or lifecycle
   contract is wrong.
3. Do not create a runner, collector, producer, evaluator, receipt schema,
   checkpoint chain, fixture family, or abstraction for a single task.
4. A click, signal, modal, hash, revision, operation ID, or HTTP 200 is evidence
   only for that fact. It is not a substitute for the required business terminal.
5. User actions must not fail silently. Errors and stale/no-op branches require
   a user-visible state plus sanitized diagnostics containing useful identifiers
   and counts.
6. Preserve unrelated behavior and user changes. Do not mass-format, rename, or
   clean adjacent code while fixing a product issue.

## 3. Risk-driven verification

Tests protect durable product contracts; the repository does **not** require a
new test file for every step, file, or small edit.

- Reuse or extend an existing focused test whenever it expresses the contract.
- Add a new test only when no durable existing home can prevent recurrence.
- During implementation run only affected focused tests, lint on touched files,
  and compile the touched modules.
- Run the retained full product suite once on the final candidate, not after
  each sub-batch.
- Do not delete or weaken a real product, PostgreSQL, security, migration,
  signing, backup, rollback, update, or user-entry assertion merely to shorten
  the Gate.

Verification depth follows risk:

| Risk | Minimum evidence |
|---|---|
| Docs/private refactor | focused static or import check |
| Pure domain logic | focused durable contract test |
| API/persistence | focused test plus real PostgreSQL/API path when adaptation, transaction, or schema behavior matters |
| Visible UI action | real UI entry, authoritative persistence, repaint, and observable failure |
| Sync/SSE/cache | independent second process or client plus revision/content convergence |
| Import/export/browser | real user entry, lifecycle/request counts, terminal result, cancel/no-drift where applicable |
| Security/release/migration | production-equivalent rehearsal, sanitized evidence, asset identity, and rollback/readback |

Headless unit tests remain offline. Real network, browser, PostgreSQL, signing,
and installation canaries run only in their explicitly authorized integration or
release environment.

## 4. Documentation

- Keep public behavior, architecture, and operating documentation accurate.
- Run `python scripts/gen_docs.py` once after the final `costflow/` code shape is
  stable, then commit any generated `docs/DEVELOPMENT.md` §8 and
  `docs/SYMBOLS.md` changes with the candidate.
- Update narrative documentation once per coherent product batch when UI,
  authority/data flow, schema, permissions, field keys, public entry points,
  release operation, or a materially new coverage area changes.
- Tests/scripts-only changes with no public behavior or operating-contract change
  do not require narrative churn; state that reason in the completion report.
- Do not regenerate documentation after every small edit.

## 5. Lean quality gate

The ordinary candidate Gate contains only product-relevant checks:

1. compile/import validation;
2. retained active pytest coverage;
3. Qt/TLS serial isolation where required;
4. a required real-PostgreSQL lane in the release environment;
5. Ruff on maintained source/tests;
6. generated-document consistency;
7. JUnit and an unambiguous process exit code.

Daily development does not generate P/T manifests, formal receipts, action
inventories, evaluator chains, or per-step checkpoints. Checkpoints are reserved
for long operations that cannot safely be repeated: migration, signing, deploy,
upload/promotion, firewall transaction, and rollback.

Never infer quality from the number of tests or actions. A candidate is GREEN
only when the specified product terminals are GREEN and the retained Gate exits
successfully.

## 6. Release and production

- Release order is: build → sign → hash/readback → backup/rollback readiness →
  deploy smoke → payload upload → feed last → update canary → version floor →
  main/tag/release readback.
- Build and sign immutable release assets once per final candidate. Verify bytes,
  SHA-256, Authenticode, signer, source/server identities, and installed image.
- Use Windows certificate-store signing. Do not pass PFX passwords through CLI
  arguments or inherited release-process environments.
- Production must not be the first environment to execute a real process
  entrypoint, psycopg adaptation, migration, background job, or rollback command.
- Browser authentication stays on the desktop. Automated tooling must not bypass
  authentication dialogs or move credentials to server services.
- Upload the update feed last. Raise the minimum client version only after a real
  previous-version update, signature, startup, login, and representative product
  canary succeeds.
- Do not overwrite tags, releases, feeds, assets, backups, or terminal manifests.
  On uncertain external state, read back before continuing.

## 7. Completion report

Report:

- exact branch/commit/tree and dirty state;
- product behavior changed and root cause;
- layers verified: service/data, UI entry, persistence, repaint, sync/import,
  diagnostics, packaging/release as applicable;
- focused and final Gate results;
- documentation updated or a precise N/A reason;
- residual product, environment, security, or performance debt without relabeling
  it GREEN.

## Definition of done

- [ ] The approved user-facing behavior reaches its authoritative terminal.
- [ ] No silent no-op, stale-success, or ambiguous blank state remains.
- [ ] Focused durable checks and every applicable real integration layer pass.
- [ ] The retained full Gate passes once on the final candidate.
- [ ] Documentation matches the final public and operating contracts.
- [ ] Release assets, deployment, update, and rollback evidence are bound to the
      intended candidate when the task includes release.
- [ ] Historical evidence is preserved and remaining debt is disclosed.
