# AGENTS.md — CostFlow development contract

This file is the binding, short operating contract for humans and AI agents.
Architecture details live in [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md); storage
and machine-replacement rules live in
[`docs/STORAGE_LIFECYCLE_RUNBOOK.md`](docs/STORAGE_LIFECYCLE_RUNBOOK.md).

Cloud-only development starts with the [current handoff](docs/CLOUD_DEVELOPMENT_HANDOFF.md#current-cloud-entry-20261009).
The coordinating agent carries the complete hash-verified canonical Start text
into each new task and executes it before dependent work; do not ask the user to
paste startup commands. A link alone does not prove Start injection. Verify the
fixed 95fda64d bootstrap first, then use a separate worktree at the task's explicit
source commit/tree; never substitute a moving branch HEAD. Runtime reference and
historical evidence live in [`docs/CLOUD_DEVELOPMENT.md`](docs/CLOUD_DEVELOPMENT.md).
Linux/headless checks do not qualify Windows DPAPI, interactive desktop,
installation or upgrades.

## 0. Authority and safety

1. GitHub `main` is the source authority. A local C/D checkout is disposable
   working state, never the only copy of completed work.
2. Do not guess business semantics, identity, permissions, overwrite, import, or
   synchronization rules. Ask when plausible choices change product behavior.
3. Before edits, verify the requested path, branch/commit, tree, and dirty set.
   Never switch, merge, refresh, or discard a dirty/ahead/diverged handoff.
4. Preserve user files and untracked work. Never run `git clean`,
   `git reset --hard`, checkout-based discarding, or broad recursive deletion.
5. Never redefine `HOME`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `TEMP`,
   `TMP`, or `CODEX_HOME` for cleanup. Resolve every destructive target as a
   literal child and require an explicit reviewed deletion list.
6. Never expose secrets in commands, logs, receipts, tests, or Git. Production
   writes, migrations, signing, upload, firewall, deployment, and rollback need
   explicit authority and a readable recovery path.
7. Historical plans and receipts are evidence only; they do not grant current
   execution authority. Do not rewrite tags, releases, feeds, or evidence.

## 1. Product boundaries

- Keep `CostFlow.py` and `costflow/app/bootstrap.py` as thin wiring layers.
- Put domain/service logic in focused `costflow/` modules; reusable Qt UI in
  `costflow/views/`; window orchestration in `costflow/app/controllers/`;
  long-running work in `costflow/workers/`; external integration in
  `costflow/integrations/`.
- Resolve application filesystem locations through `costflow/paths.py`.
- `costflow` must never import the `CostFlow.py` launcher.
- Never edit `costflow/integrations/legacy_lark_ramp_transformer.py`; extend the
  adapters around this frozen byte-for-byte transformer.
- Browser credentials and profiles stay on the desktop, never in server APIs,
  Admin, workers, or AI services.

## 2. Minimal implementation flow

1. Define the real user path and business terminal: entry, scope, authority,
   persistence, repaint/cross-client effect, and observable failure.
2. Fix the narrowest shared root cause. Avoid parallel view-specific patches,
   speculative frameworks, one-task runners, receipt chains, and abstractions.
3. Preserve unrelated behavior and user changes. Do not mass-format, rename,
   regenerate, or clean adjacent code.
4. User actions must not fail silently. Failures and stale/no-op branches need
   visible state plus sanitized identifiers and counts.
5. During implementation run focused checks only. Run the retained full product
   gate once on the final candidate.
6. Before a planned shutdown or overnight boundary, commit and push completed
   work to its task branch; never leave the only copy dirty on C or D.

## 3. Risk-driven verification

| Change | Minimum evidence |
|---|---|
| Docs/private refactor | focused static/import check |
| Pure domain logic | focused durable contract test |
| API/persistence | focused test plus real PostgreSQL/API path when relevant |
| Visible UI | real entry, persistence, repaint, and visible failure |
| Sync/SSE/cache | independent client plus revision/content convergence |
| Import/export/browser | real entry, terminal result, cancel/no-drift |
| Security/release/migration | production-equivalent rehearsal and rollback/readback |

Do not weaken real product, PostgreSQL, security, migration, signing, backup,
rollback, update, or user-entry assertions merely to make a gate pass.

## 4. Documentation and quality gate

- Keep public behavior, architecture, and operating docs accurate.
- After the final `costflow/` code shape is stable, run
  `python scripts/gen_docs.py` once and commit generated §8/SYMBOLS changes.
- Tests/scripts-only changes without public or operating impact need no narrative
  churn; say why in the completion report.
- The candidate gate is compile/import, retained pytest, required Qt/TLS
  isolation, real PostgreSQL lane in the release environment, Ruff, generated
  documentation consistency, JUnit, and an unambiguous exit code.

## 5. Resource lifecycle

- One primary checkout plus at most four active task worktrees per machine.
- Retire a merged or abandoned worktree within 24 hours after task archival.
- Ordinary build/test output expires after 7 days. Raw release evidence expires
  after the successor release is accepted and no later than 30 days.
- Desktop and server retain the current release plus one verified rollback.
- End every task by reconciling its branch, task conversation, worktree, build
  output, and temporary evidence.
- `scripts/storage_lifecycle_audit.py` is inventory-only. Cleanup always requires
  a literal, reviewed manifest; never add a broad delete or prune mode.
- C/D storage is cache, not backup. Existing provider-managed Tencent Cloud
  backups that are verified to cover the production database, plus the
  already-operated server/OneDrive path, remain external controls; do not
  create a second repository-owned backup stack.

## 6. Release and production

- Release order: build → sign → hash/readback → backup/rollback readiness →
  deploy smoke → payload upload → feed last → update canary → version floor →
  main/tag/release readback.
- Build and sign immutable assets once. Verify SHA-256, Authenticode, signer,
  source/server identities, and installed image.
- Production accepts prebuilt hash-bound images only; never build there.
- Before deploy, verify disk headroom, recent accepted backup evidence, and the
  exact current plus rollback identities. A failed preflight blocks mutation.
- Production must not be the first real process, psycopg, migration, background
  job, or rollback execution environment.
- Do not overwrite external assets. On uncertain external state, read back first.

## 7. Completion report

Report exact branch/commit/tree and dirty state; behavior and root cause; layers
verified; focused and final-gate results; documentation impact; and remaining
product, environment, security, storage, or performance debt.

## Definition of done

- [ ] The approved behavior reaches its authoritative business terminal.
- [ ] No silent no-op, stale-success, or ambiguous blank state remains.
- [ ] Focused checks and every applicable real integration layer pass.
- [ ] The retained full gate passes once on the final candidate.
- [ ] Documentation matches the final public and operating contracts.
- [ ] Release/deploy work binds assets, backup readiness, rollback, and target.
- [ ] Completed work is pushed; temporary resources are reconciled.
