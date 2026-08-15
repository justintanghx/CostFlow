# CostFlow 2.2.3 product recovery plan

Status: approved for implementation

Product scope: correctness, security, completeness, localization, integration,
and release simplification; no new business feature

Expected starting commit: `e37651add459a3627cc4239a82cd8a4a95538e4a`

Working branch: `codex/2.2.3-product-recovery`

## 1. Goal and authority

CostFlow 2.2.3 closes the escaped product risks documented in
[`COSTFLOW_2_2_2_EXECUTION_FAILURE_POSTMORTEM.md`](COSTFLOW_2_2_2_EXECUTION_FAILURE_POSTMORTEM.md)
and permanently retires the Phase/formal control-plane authority that displaced
product verification in 2.2.2.

The release serves approximately ten users. Correctness, authority, security,
recoverability, and clear user state take priority over adding features.

Rules:

- One repository writer; read-only audits may run in parallel.
- Preserve `.costflow-release/` and all historical 2.2.2 evidence.
- Do not edit the frozen legacy Lark/Ramp transformer.
- Do not translate or rewrite company Cost Code Dictionary business content.
- Do not create a replacement producer/collector/evaluator/receipt framework.
- Website Lark and Ramp capture are release gates; manual upload is a fallback,
  not equivalent website evidence.

## 2. Delivery sequence

### Batch 0 — governance and control decoupling

1. Commit this plan, the 2.2.2 postmortem, and the lean `AGENTS.md`.
2. Classify existing scripts/tests by executable capability:
   `KEEP`, `MERGE`, `RETIRE_KEEP_HISTORY`, or `DELETE_AFTER_REPLACEMENT`.
3. Remove old exact-41/formal/P-T/checkpoint/2.2.2 receipt contracts from the
   ordinary CI and local Gate while retaining real product tests.
4. Simplify the existing Gate; do not create a parallel runner:
   - compile/import;
   - retained pytest;
   - Qt/TLS serial lane;
   - real PostgreSQL release lane;
   - Ruff;
   - generated-doc check;
   - JUnit and exit code.
5. Make the old 2.2.2-only release entry fail closed for 2.2.3 until its useful
   build/sign/deploy/feed capabilities are converted to a version-independent
   path.

Product work starts after focused checks prove the lean Gate still collects the
retained product tests, Qt/TLS isolation, and real-PG lane.

### Batch 1 — authoritative view and presentation contract

Create one shared fourteen-view contract using the existing runtime-presentation
and view-authority seams. Each view declares:

- authoritative read model and scope;
- canonical field keys and accepted source aliases;
- required, optional, calculated, amount, and link fields;
- project/all-project coverage rules;
- verified-empty prerequisites;
- footer, summary, widget, and export fields;
- translation keys for system labels.

Extend the existing read-model envelope additively:

```text
state: ready | verified_empty | building | incomplete | failed
presentation_contract_version: string
missing_requirements: string[]
```

Existing `scope`, `total_count`, `revision`, and `content_hash` remain and become
mandatory validation inputs. The extension must remain readable by 2.2.2 clients
during the controlled update window; old fields are not renamed or removed.

Client behavior:

- `verified_empty`: render an explicit no-data state for the selected scope.
- `building`: show projection progress and keep the action cancellable.
- `incomplete`: show which authority requirement is missing and provide retry.
- `failed`: clear stale success presentation and show a sanitized error ID.
- Never render `building`, `incomplete`, or `failed` as an indistinguishable
  blank table.
- Project change, completed projection, or relevant SSE event invalidates the
  old scope cache and performs one authoritative revalidation.

Known fixes use this same contract, not per-view patches:

- map `ccd_code` to canonical `code` for Cost Code Dictionary;
- audit Project Info, Contract Ledger, URL/link, amount, and identity aliases;
- preserve all company descriptions/translations exactly;
- calculate paged FLOW footer/summary from a server aggregate bound to the same
  query, scope, revision, and full-content hash;
- never label a 200-row local subtotal as all filtered results.

Run one production-like snapshot coverage/backfill across all active projects.
For every view record authoritative row count, required-field completeness,
state, revision, and content hash. A project may be empty only when its declared
business prerequisites prove `verified_empty`.

### Batch 2 — password, MFA, sessions, and recovery

Make Business API `POST /auth/password` the only desktop self-service password
mutation authority.

Desktop sequence:

1. validate password policy locally for immediate feedback;
2. reauthenticate the current password;
3. if a verified MFA factor exists, challenge TOTP and obtain an AAL2 access
   token;
4. call Business API with that access token and actor session ID;
5. on success clear remembered password ciphertext and require an ordinary
   login before it can be stored again.

Server sequence:

- validate the authenticated user and active actor session;
- inspect the trusted JWT assurance level;
- require AAL2 when the account has verified MFA;
- perform the backend password mutation;
- clear force-password-change state;
- revoke other live sessions;
- write sanitized auth audit with operation/diagnostics IDs;
- return stable error codes, not upstream English exception text.

Do not trust a client-provided `mfa=true` flag. Do not place the current password
or TOTP in Business API logs.

Add a non-public break-glass operator command through the existing Admin service
boundary. It creates a one-time recovery credential, forces password change and
MFA on next login, emits an audit event, and never prints or persists the secret
outside the operator's immediate secure channel. No public recovery endpoint is
added.

Release signing uses the Windows certificate store by thumbprint only. Release
subprocesses explicitly remove inherited PFX password variables.

### Batch 3 — bilingual UI and diagnostic boundary

Move every system-owned visible string through the existing translation service:

- menus, toolbars, view and column titles;
- buttons, dialogs, context menus and tooltips;
- progress, loading, empty, stale, incomplete, and failed states;
- status/footer text and dynamic templates;
- auth, permission, import/export, network, and server errors.

Translation is key-driven in both directions. Do not derive an English key by
reverse-looking-up a Chinese display string. Dynamic values are parameters to a
translation template.

Business values are opaque:

- company dictionary English/Chinese descriptions remain unchanged;
- raw imported values remain unchanged;
- exports translate system column headers according to current UI language but
  never translate data cells.

Remove raw `revision`, revision hash, and event sequence from normal status and
footer UI. Preserve them in cache/OCC/SSE contracts and sanitized diagnostics.

### Batch 4 — mutations, permissions, links, clipboard, and export

For Project Info and every directly affected master/data view, verify this
terminal path:

```text
real UI action
→ Business API permission/OCC
→ PostgreSQL commit
→ audit/event
→ scoped projection
→ SSE
→ current-window repaint
→ independent second-process readback
```

Cover:

- edit and restore original value;
- delete and restore;
- multi-cell paste where supported;
- copy-cell clipboard terminal;
- open-link URI dispatch terminal;
- CSV and XLSX bytes, rows, fields, and values;
- admin/editor/guest and denied paths;
- stale revision, missing row, and server failure.

A control click or modal is not acceptance. Failure must leave an explicit UI
state and diagnostics ID, never a silent no-op.

### Batch 5 — imports, website capture, and exactly-once lifecycle

All eleven import entries use the existing durable lifecycle:

- preview POST transport retries disabled;
- one stable `run_id` per user operation;
- disconnect resumes/queries the same run;
- parse and reconcile execute once;
- progress remains observable;
- cancel is idempotent and creates no business drift;
- confirm is exactly once;
- completion triggers scoped projection/SSE/repaint.

Verification:

- each import type uses a small real fixture for UI select → preview → cancel;
- Speed Lark, Payment Lark, Ramp construction, and Ramp other are distinct;
- one 3,100-row Ramp run proves the heavy confirm path and is not repeated for
  language, packaging, or action-matrix permutations;
- ingress/business diagnostics mechanically count POST, parse, reconcile,
  confirm/apply, cancel, and resulting jobs;
- export consumes the same view presentation contract.

Website capture remains desktop-only:

```text
desktop Playwright persistent profile
→ real website login/download
→ raw-file upload
→ Business API authoritative parse/import
```

Business API, Admin, AI, and workers must not install Playwright or receive the
website profile/credentials. Authentication challenges may be completed once by
the user; automation must not bypass the authentication dialog. Real Lark and
Ramp download/upload canaries are both required before release. Manual upload
remains available and visibly distinguished from website capture.

### Batch 6 — production-equivalent qualification

Restore a production-schema snapshot into an isolated PostgreSQL environment and
start the same Business, Admin, AI, projection, and retention entrypoints used in
production. Use real psycopg and candidate dependencies.

Exercise independently:

- startup/health/login/heartbeat;
- diagnostics record/related/admin audit;
- retention scheduler/result;
- projection claim/run/result/audit;
- import lifecycle;
- mutation/revision/hash/SSE;
- AI authenticated request boundary;
- migration apply/readback/rollback/reapply;
- service rollback and DB restore readback.

All expected processes must execute. Required invariants:

```text
unexpected_exception_count = 0
nonterminal_job_count = 0
unexpected_data_drift = 0
diagnostics_json_roundtrip = true
rollback_readback = true
```

Use two independent desktop processes/sessions/caches for the final mutation/SSE
check. Ordinary edits must use incremental projection and remain interactive.
The accepted 31.6s/61.2s full-projection debt remains disclosed, must not block
the UI, and must not be triggered by an ordinary edit.

## 3. Test and Gate strategy

During a batch:

- run the smallest existing test modules that protect its root cause;
- add assertions to those files before creating any new test file;
- run Ruff only on touched Python files and tests;
- compile touched modules;
- run the relevant real PG/API/UI canary once the lower layers pass.

Candidate Gate runs once and contains:

1. compile/import;
2. retained full pytest without old formal-schema-only nodes;
3. Qt/TLS serial checks;
4. required real-PG checks with zero silent skips;
5. Ruff;
6. generated docs consistency;
7. JUnit and exact exit status.

The old 41-action driver and old evaluator do not run. Their product-relevant
assertions are kept in the smaller semantic risk matrix:

1. startup/login/MFA/session;
2. fourteen-view completeness and bilingual presentation;
3. edit/delete/restore/permissions and independent-client convergence;
4. clipboard/link/export;
5. eleven imports and exactly-once lifecycle;
6. real Lark/Ramp website capture;
7. production entrypoints/rollback;
8. installation/update/signed bytes.

## 4. Safe framework retirement

Physical deletion occurs only after product batches are GREEN.

**Keep** real business, PostgreSQL, permission, SSE, import, security, update,
signing, backup, and rollback assertions.

**Merge** mixed files by extracting those assertions and removing only old
action inventory, exact-H receipt, formal schema, hard-coded historical path,
and framework self-test portions.

**Retire** semantic/product/full-cloud producers, P/T identity, checkpoint
chains, old evaluator, and 2.2.2 Prepared/Terminal orchestration after all active
CI/release imports are removed.

**Delete** a script/test pair only when:

- no CI, Gate, release, Dockerfile, compose, systemd, docs, or operational caller
  remains;
- useful behavior has a named retained replacement;
- `pytest --collect-only` and the retained candidate Gate remain complete;
- the file is not still required for 2.2.2 rollback.

Move stable secret-redaction helpers out of Phase-named scripts before removing
their old wrapper. Remove unused Phase scripts from server Docker build inputs.

## 5. Release sequence

After all product batches and the retained candidate Gate are GREEN:

1. bump product/feed/installer version coherently to 2.2.3;
2. freeze one clean candidate commit/tree and source archive;
3. build immutable server images and repeat startup/readback in shadow;
4. build and certificate-store-sign Windows EXE, Portable, Setup, Full Setup,
   full/delta packages and feed metadata once;
5. verify bytes, SHA-256, Authenticode, signer, and installed image;
6. run the eight-item semantic risk matrix on installed candidate bytes;
7. complete real Lark and Ramp website canaries;
8. verify production backups and the rehearsed rollback transaction;
9. deploy server/migrations and run four-entry smoke plus data-completeness smoke;
10. upload payloads and read back without cache; upload feed last;
11. update a disposable 2.2.2 installation to 2.2.3 and complete signature,
    startup, login, and representative-view checks;
12. only then raise `MIN_CLIENT_VERSION` to 2.2.3;
13. fast-forward main, create annotated `v2.2.3`, publish GitHub Release, and
    read back all identities;
14. write one immutable componentized release manifest.

## 6. Release acceptance

2.2.3 is ready only when all are true:

- every active project and all fourteen views report a correct explicit state;
- no blank page can hide building, incomplete, failed, or stale authority;
- fields, footer, summary, widgets, and export share one contract;
- company dictionary business content is unchanged;
- Chinese and English system UI are complete and raw revision is hidden;
- MFA password change reaches server-enforced AAL2 and clears old remembered
  password state;
- mutations, permissions, imports, website capture, SSE, install, update, and
  rollback reach their business terminals;
- old exact-41/formal/P-T/checkpoint machinery no longer controls Gate/release;
- the retained full Gate and production-equivalent rehearsal are GREEN;
- no PRODUCT_RED, SECURITY_RED, identity mismatch, unexplained data drift, or
  unclosed release risk remains.

Expected engineering duration is eight to fourteen focused working days.
Third-party website authentication waiting time is external to that estimate.
Progress is measured by closed root-cause batches and business terminals, not by
test, receipt, or Phase counts.
