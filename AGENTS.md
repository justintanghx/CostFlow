# AGENTS.md — CostFlow product-development contract

This binding contract applies to humans and AI agents. Architecture: [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md).
Storage and machine replacement: [`docs/STORAGE_LIFECYCLE_RUNBOOK.md`](docs/STORAGE_LIFECYCLE_RUNBOOK.md).

## 0. Identity and filesystem safety

1. Verify the requested workspace, branch or commit, tree, remotes, and existing
   dirty set before editing. Never silently refresh, switch, merge, or discard a
   dirty, ahead, detached, or diverged handoff.
2. GitHub is the only source-code authority. Local clones and worktrees are
   replaceable caches, not the only copy of completed work.
3. Preserve user files, dirty worktrees, untracked files, and ignored evidence.
   Never use `git clean`, `git reset --hard`, checkout-based discarding, broad
   recursive deletion, or `docker system prune -a`.
4. Never redefine `HOME`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `TEMP`,
   `TMP`, or `CODEX_HOME` for cleanup. Resolve every destructive target to a
   literal absolute path and prove it is a disposable child of the approved root.
5. Cleanup requires a read-only manifest and explicit approval for each target.
   Dirty, untracked, ignored, or unreferenced detached content must state the
   permanent-loss risk. Prefer reversible cleanup; stop when identity is unclear.
6. Never expose secrets in commands, logs, receipts, tests, or the repository.
   Production writes, migration, signing, upload, firewall, promotion, backup
   deletion, and rollback require explicit authority and a recovery path.
7. Historical plans, failures, receipts, and release evidence are immutable
   history. They do not grant future execution authority after supersession.
8. Do not guess business semantics. Ask before choosing among plausible
   authority, overwrite, permission, identity, import, or synchronization rules.

## 1. Product and code boundaries

- Keep `CostFlow.py` and `costflow/app/bootstrap.py` as thin launch/wiring layers.
- Put pure logic in focused `costflow/` domain or service modules; reusable Qt UI
  in `costflow/views/`; MainWindow orchestration in the matching
  `costflow/app/controllers/` mixin; long work in `costflow/workers/`; and browser
  or network integration in `costflow/integrations/`.
- Resolve filesystem locations through `costflow/paths.py`. The `costflow`
  package must never import the `CostFlow.py` launcher.
- Never edit `costflow/integrations/legacy_lark_ramp_transformer.py`; it is a
  frozen byte-for-byte business transformer. Change adapters around it.
- Browser credentials and user browser profiles stay on the desktop. Never bypass
  authentication dialogs or move credentials into server or backup services.
- Preserve unrelated behavior and user changes. Do not mass-format, rename, or
  clean adjacent code during a focused task.

## 2. Minimal implementation workflow

1. Bind the exact workspace and baseline, read the nearest contract, and record
   the pre-existing dirty set.
2. Define the user path and business terminal: entry point, scope or row,
   authoritative persistence, repaint, cross-client/import effect, and observable
   failure behavior.
3. Fix the narrowest shared root cause. Do not patch every visible surface when
   a shared data, presentation, session, or lifecycle contract is wrong.
4. Reuse an existing focused test when it expresses the contract. Add a new test
   only when no durable existing home can prevent recurrence.
5. Run affected focused tests, compile touched modules, and lint touched files.
   Run the retained full product gate once on the final candidate.
6. After the final `costflow/` shape is stable, run `python scripts/gen_docs.py`
   once and commit any generated `docs/DEVELOPMENT.md` §8 or `docs/SYMBOLS.md`
   changes. Update narrative docs only when public or operating behavior changed.
7. Do not create a runner, evaluator, receipt schema, checkpoint chain, fixture
   family, or abstraction for a single task. Checkpoints are for long operations
   that cannot safely be repeated.
8. Before a planned shutdown or when work crosses a day, commit completed changes
   and push the task branch. Never leave the only recoverable work on C: or D:.

## 3. Risk-driven verification

Evidence must prove the required business terminal, not merely a click, signal,
HTTP 200, hash, revision, operation ID, or process exit.

| Risk | Minimum evidence |
|---|---|
| Docs/private refactor | focused static, link, or import check |
| Pure domain logic | focused durable contract test |
| API/persistence | focused test plus real PostgreSQL/API path when relevant |
| Visible UI action | real entry, authoritative persistence, repaint, visible failure |
| Sync/SSE/cache | independent client plus revision/content convergence |
| Import/export/browser | real entry, lifecycle counts, terminal, cancel/no-drift |
| Security/release/migration | production-equivalent rehearsal and rollback/readback |

- User actions must not fail silently. Stale/no-op/error branches require a
  visible state and sanitized diagnostics with useful identifiers and counts.
- Headless unit tests stay offline. Real network, browser, PostgreSQL, signing,
  installation, and restore canaries run only in authorized environments.
- Never delete or weaken product, PostgreSQL, security, migration, signing,
  backup, rollback, update, or user-entry assertions merely to shorten a gate.
- A candidate is GREEN only when every specified product terminal and the
  retained gate are GREEN. Test or action counts do not establish quality.

## 4. Resource lifecycle and replaceable development machines

- Use one primary workspace and at most four active task worktrees. Retire a
  worktree within 24 hours after merge or approved abandonment and task archive.
- Keep ordinary build/test output for at most seven days. Keep raw release
  evidence for at most 30 days after the successor release is accepted.
- Desktop and server retain only current plus one verified rollback generation.
  Removing a worktree never implies deleting its branch, tag, or commit reference.
- Task closeout covers the task branch, conversation archive, worktree, build
  output, temporary evidence, and residual-risk report together.
- C: and D: provide no backup SLA. Database backups go encrypted to private COS
  and OneDrive; recovery private keys live on two independent encrypted offline
  media. D: may hold only a short-lived restore cache.
- Use `scripts/storage_lifecycle_audit.py` for read-only Gate-L/Gate-F manifests.
  It never authorizes deletion. Follow the linked runbook for retention, cloud
  verification, restore drills, and machine replacement.

## 5. Release, production, and reporting

- Release order: build → sign → hash/readback → backup/rollback readiness → deploy
  smoke → payload upload → feed last → update canary → version floor → main/tag/release readback.
- Build and sign immutable assets once per final candidate. Verify SHA-256,
  Authenticode, signer, source/server identity, and the installed image. Use the
  Windows certificate store; never pass PFX passwords by CLI or inherited env.
- Production never builds images and is never the first environment to execute a
  real entrypoint, psycopg adaptation, migration, background job, or rollback.
- Production deploys require `scripts/production_storage_gate.py`: 15 GiB free,
  12 GiB projected, fresh dual-cloud backups, independent restore evidence, and
  exact current/rollback image identities.
- Do not overwrite tags, releases, feeds, assets, backups, or terminal manifests.
  On uncertain external state, read back before continuing.
- Report exact branch/commit/tree and dirty state; user-visible behavior and root
  cause; layers verified; focused and final gate results; documentation status;
  artifact/backup/rollback identity; and residual product, environment, security,
  storage, or performance debt without relabeling it GREEN.
- Done means the approved behavior reaches its authority, failures are visible,
  applicable focused and real layers pass, docs match, release/rollback evidence
  binds the intended candidate, historical evidence is preserved, and remaining
  debt is disclosed.
