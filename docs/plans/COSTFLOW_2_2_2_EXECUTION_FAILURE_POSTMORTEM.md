# CostFlow 2.2.2 execution failure postmortem

Status: final internal engineering postmortem

Audience: CostFlow product owner and maintainers

Released desktop source identity: `9eb9172a1074ef94f09fded54858fd728bf8ec0e`

Released server/tag identity: `e37651add459a3627cc4239a82cd8a4a95538e4a`

## 1. Executive conclusion

CostFlow 2.2.2 reached users with substantial real work completed: the shared
PostgreSQL authority, server services, migrations, signed Windows assets, update
feed, production endpoints, business calculations, imports, and many regression
tests are genuine. The release nevertheless missed visible product defects that
the Phase 1–9 plan explicitly intended to prevent.

The central failure was not a lack of effort or test volume. It was a loss of
signal. The execution increasingly measured operation IDs, receipt schemas,
hashes, runner coverage, and framework transitions while under-measuring the
business terminals seen by a user: correct non-empty data, correct fields,
persisted edits, repaint, independent-client convergence, authenticated update,
and complete bilingual UI.

This document does not revoke genuine GREEN evidence and does not relabel any
historical RED. It records which conclusions were narrower than their names and
which missing observations allowed product defects to escape.

## 2. Control-plane scale

The final repository snapshot contained approximately:

| Area | Files | Lines |
|---|---:|---:|
| `scripts/` | 109 | 85,250 |
| `tests/` | 482 | 160,242 |
| Phase/formal/release control scripts | 63 | 78,911 |
| Phase/formal/runner/receipt tests | 56 | 55,341 |
| Tests in that control subset | 1,035 | — |

These numbers are not, by themselves, evidence of waste. The failure is that a
large part of the control subset verified the test and receipt machinery rather
than a distinct product risk. At the same time, long-running product tests such
as cloud-view authority, master editing, and MainWindow smoke remained expensive,
so deleting control tests alone would not have made the release fast.

The lesson is to preserve every durable product/security/rollback assertion,
remove self-referential orchestration, and reduce expensive product fixtures by
sharing setup without weakening their assertions.

## 3. Phase-by-phase accounting

### Phase 1 — `PARTIAL_OR_PROXY`

**Planned outcome**

- One combined Oracle for recognition, calculations, approved changes, manual
  precedence, lifecycle, and the fourteen product views.
- One product inventory derived from real shipping entry points.

**What was reliable**

- Recognition and calculation ownership was made explicit.
- The plan correctly separated 2.1.27 recognition, 2.2.0 mature calculation,
  and approved 2.2.2 changes.
- Stable internal identities and important finance invariants were protected.

**What was missing or too weak**

- The inventory primarily described operations and identities, not a per-view
  contract for required fields, scope coverage, non-empty prerequisites,
  presentation aliases, footer/summary, and explicit loading/error states.
- System UI text, company business content, and internal diagnostic metadata
  were not separated into a durable localization boundary.
- Authentication coverage did not distinguish current-password AAL1 from the
  AAL2 required when MFA protects a password mutation.

**Product consequence**

Business numbers could satisfy the Oracle while a project view was empty, a
field was mapped to the wrong key, a summary was partial, or a security dialog
failed at its actual authority boundary.

### Phase 2 — `FAILED_CONTROL_METHOD`

**Planned outcome**

Phase 2 explicitly said `REUSE FIRST`, `new framework=0`, `new test file=0`, one
bounded discovery universe, one repair batch, and one recheck.

**What happened**

- Registry and manifest coverage became a dominant success signal.
- New producers, collectors, evidence schemas, drivers, checkpoints, and tests
  accumulated across later recovery loops.
- Framework failures repeatedly caused new control work without equivalent new
  product observation.

**Product consequence**

Time and review capacity were diverted from the visible data, authentication,
localization, installation, and website paths. A complete registry proved that
IDs were enumerated; it did not prove that the corresponding product behavior
was correct.

### Phase 3 — `PARTIAL_OR_PROXY`

**Planned outcome**

- Real Qt import of both 3,100-row other Ramp and 520-row construction Ramp.
- Exactly-once preview/confirm, idempotent replay, a 3,620-row snapshot, and a
  continuous Qt → API → PostgreSQL → job → projection → SSE → repaint chain.
- One exact product H and one source archive for all later evidence.

**What was reliable**

- The 3,100-row Ramp reconciliation and exactly-once behavior gained strong
  evidence, including one POST, one parse/reconcile, one confirm, and no drift.
- The input identity and difficult duplicate/Link cases were carefully studied.

**What was missing or too weak**

- Not every planned form/replay/continuous UI chain was freshly executed in the
  same candidate; some conclusions transferred persisted evidence.
- Later candidate history changed product files, so the original exact-H
  continuity did not survive through the final desktop candidate.

**Product consequence**

Form-specific UI and refresh behavior, reconnect/resume behavior, and signed
candidate integration were not all covered by the strongest Ramp evidence.

### Phase 4 — `RETAIN_GREEN_LIMITED`

**Planned outcome**

One exact-H BUSINESS terminal across recognition, calculation, lifecycle,
fourteen views, PostgreSQL, and release bindings.

**What was reliable**

The 22/22 business Oracle matrix is useful evidence for business semantics and
should remain a regression asset.

**What was missing or too weak**

The Oracle did not require, for every user-visible view and project scope:

- authoritative row count and coverage;
- all required presentation fields and aliases;
- explicit verified-empty versus incomplete/error state;
- correct footer, summary, widget, and export values.

**Product consequence**

The Cost Code Dictionary key error, blank selected-project view, missing fields,
and partial footer could pass without contradicting the Oracle.

### Phase 5 — `PARTIAL_OR_PROXY`

**Planned outcome**

Complete runtime coverage of menus, toolbar, context actions, fourteen views,
search/filter/sort, editing, delete/restore, links, clipboard, imports, exports,
language, auth, permissions, jobs, diagnostics, and cross-client behavior.

**What was reliable**

- 218 runtime operations and 74 scenarios completed with no missing IDs inside
  that executed set.
- Stable semantic control IDs remain useful for focused UI tests.

**What was missing or too weak**

- The larger inventory contained roughly 542 operations; hundreds were marked
  satisfied without runtime through identity or source evidence.
- Some edits were represented by double-click, delete/restore by cancelling a
  confirmation, and export/link by opening an entry point.
- These actions did not prove persistence, authoritative readback, repaint,
  output bytes, clipboard content, or URL dispatch.

**Product consequence**

“The action exists” was reported too close to “the feature works.” Failures in
actual edit, restore, export, link, localization, and import terminal behavior
remained possible.

### Phase 6 — `PARTIAL_OR_PROXY`

**Planned outcome**

Full-cloud authority for 63 mutations, 10 jobs, 11 imports, fourteen views, two
clients, and zero local business authority.

**What was reliable**

- Mutation, job, import lifecycle, permissions, revision, audit/event, and
  server-authority work produced substantial real coverage.
- The move away from local SQLite business authority was materially verified.

**What was missing or too weak**

- View evidence leaned on revision/content hash without requiring non-empty and
  complete presentation rows for every active project.
- Some “two client” checks used two MainWindow instances in one process rather
  than independent process/session/cache boundaries.
- The 11 import result did not mean that every signed desktop UI entry completed
  selection, preview, cancel/confirm, projection, and repaint.

**Product consequence**

Incomplete cache publication, empty project scope, stale UI, and true
cross-process SSE/session defects could escape.

### Phase 7 — `PARTIAL_WITH_REAL_RED`

**Planned outcome**

Restore rehearsal, candidate audit, production-equivalent performance,
independent clients, weak network, query plans, and final release identity.

**What was reliable**

- Performance and cancellation investigations found real defects.
- Incremental/full projection behavior and query risks received meaningful work.

**What was missing or too weak**

- Not every production process entrypoint and background task ran against real
  psycopg and the production-equivalent schema before deployment.
- Fake cursor tests accepted raw Python dictionaries that real psycopg rejected
  for JSONB; the diagnostics retention defect therefore appeared in production.
- Weak-network and independent-process paths were not all bound to the final
  candidate. Full projection remained an accepted 31.6s/61.2s debt.

**Product consequence**

Production was used as the first complete integration environment for one
server path. Background audit/retention failed and required a server hotfix.

### Phase 8 — `INCOMPLETE_ACCEPTANCE`

**Planned outcome**

One full quality Gate, one signed build, installation of those bytes, complete
signed-GUI behavior, Full Setup clean install/login, and one final evaluator.

**What was reliable**

- The final retained quality run reported 5,524 passed and one skipped.
- Released Windows assets were hashed and Authenticode-signed.
- Exact installed image startup, login, views, search/filter/sort and self-test
  obtained real evidence.

**What was missing or too weak**

- The last complete signed run stopped after 18 completed actions, one started
  action, and 22 unexecuted actions.
- `exact_41_green=false` and `old_evaluator_green=false` remained historical
  truth; equivalent-evidence decisions did not execute those missing actions.
- Full Setup did not gain a fresh independent authenticated product session.

**Product consequence**

Signed-byte editing, delete/restore, imports/exports, language, revision/SSE,
and clean-install login retained packaging/integration uncertainty.

### Phase 9 — `OPERATIONS_GREEN_WITH_GAPS`

**Planned outcome**

Backups, migration/deploy, service smoke, 8443 transaction, feed-last, update
canary, version floor, main/tag/GitHub Release, and immutable terminal.

**What was reliable**

- Migrations 013–043, five services, four public entries, server identity,
  diagnostics hotfix, firewall close/reopen/close, COS/feed-last, remote main,
  annotated tag, and GitHub Release have direct operational evidence.

**What was missing or too weak**

- The rollback path was prepared and read back but not executed as a full
  production-equivalent restoration before the first production write.
- The update canary verified updated bytes and startup but stopped at the login
  window; authenticated product use was transferred from earlier evidence.
- Lark/Ramp website collection remained environment-blocked; manual upload was
  valid fallback but not website-collection GREEN.
- Signing credential hygiene remained debt even though final signing used the
  Windows certificate store.

**Product consequence**

Recovery confidence, update-after-login behavior, website automation, and
credential hygiene were weaker than the rest of the production release chain.

## 4. Escaped issues and systemic risk

The following are one connected product-quality problem set, not isolated UI
cosmetic bugs:

1. A selected project can show an empty view without distinguishing genuine
   emptiness from missing projection, incomplete cache, or server failure.
2. Presentation aliases are incomplete; the known example is `ccd_code → code`,
   with Project Info, Contract Ledger, and link fields requiring the same audit.
3. FLOW is client-paged at 200 rows while its footer can describe a partial
   local subtotal as all filtered results.
4. System UI localization is not end-to-end; Chinese mode can display English
   labels/status, and reverse-translation paths can make English inconsistent.
5. Internal revision identifiers are exposed to users without product meaning.
6. Password change reauthenticates at AAL1 and then updates directly through the
   desktop Supabase client, which fails for MFA-protected users requiring AAL2.
7. Remembered DPAPI ciphertext can retain the old password after a successful
   change, causing the next login to fail confusingly.
8. Some mutation, import, export, link, clipboard, independent-session SSE,
   install/update, and rollback terminals were represented by proxy evidence.
9. Real website capture was not closed even though manual file upload worked.

Company Cost Code Dictionary translations and descriptions are authoritative
business content. They are not an escaped issue and must not be rewritten as
part of presentation or localization repair.

## 5. Permanent lessons

1. Test IDs do not equal business coverage.
2. Qt signal/modal/click does not equal business completion.
3. Equal revision/hash does not prove complete fields, projects, rows, or sums.
4. Two windows in one process do not prove independent-client convergence.
5. A fake database cursor cannot qualify real driver adaptation.
6. Service health does not prove the user entry path.
7. AAL1 does not satisfy an AAL2 mutation requirement.
8. Historical evidence can be reused only for the exact invariant it proves.
9. A waiver records accepted risk; it never creates missing product evidence.
10. Production must replay a transaction already exercised in a production-
    equivalent environment.
11. Evidence and release control should be much smaller than the product whose
    quality they protect.

The implementation response is defined in
[`COSTFLOW_2_2_3_PRODUCT_RECOVERY_PLAN.md`](COSTFLOW_2_2_3_PRODUCT_RECOVERY_PLAN.md).
