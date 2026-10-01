# Deployment contract and SQLite oracle follow-up — local only

Checkpoint `67d1823ed276b56dcd7c85e25e30b25692ed0277` is preserved as this
commit's ancestor. No push, CI, PR, main, deployment, authentication, account or
spending action occurred. Product code and immutable migration files are unchanged.

## The 60 failures and their bounded repair

Accessible raw evidence is under `/workspace/costflow-c-fixes-20261001`:
`deploy-baseline.xml` from untouched ed1f had62 failures/162passes; the repaired
09dc module had60 failures/164passes on the same224 nodes, no new failures.
Full current evidence is `/workspace/costflow-deploy-followup-20261001`:
`failure-reconciliation.json`, `after-first.xml`, `deploy-final.xml` and logs.
The ledger preserves every original failure message and explicit old/new node
correspondence; eight version-parameter node IDs are retargeted, not omitted.

| First-failure cause family | Nodes | Precise mechanism |
|---|---:|---|
| Successor CLI/floor arguments | 3 |2.4.0 rejected by current CLI choices before intended path |
| Backup/rollback version | 7 |Unsupported successor version rejected before identity readback |
| Signed/feed/canary chain | 3 |Signed fixture release rejected before drift checks |
| Floor promotion | 7 |Old target chose legacy promotion-schema parser |
| Deployment restart/order | 7 |Old target chose042–044 and legacy service lifecycle |
| Current-release059 rejection | 1 |Old target failed profile-version validation first |
| Compose policy | 12 |Old target selected legacy service-list format instead of JSON policy |
| Successor apply | 13 |Old target rejected provider-firewall contract before later drift checks |
| Missing security readback | 4 |Old target selected042–044, omitting required045/056 guard tokens |
| Quiescence | 1 |Old target did not select full current writer/database quiescence |
| Canonical catalog | 1 |042–044 fixture versus required045–086 assertion |
| Scalar dependencies | 1 |Old fixture catalog lacked required086 |
| Total | **60** |Stale current-release fixture routing; no first-failure environment error |

These categories explain the first failure, not necessarily every downstream
path. The first scoped correction run passed59/60. The final remaining test
reached the strict floor-receipt validator and exposed another stale fixture:
current previous feed is2.4.5, while the successful current-floor fixture still
reported2.3.4. Only that successful current-feed fixture was aligned with
`PREVIOUS_VERSION`; separate actual-previous-process and negative-floor cases
retain historical2.3.3/2.3.4 behavior.

Repairs use `SHIPPING_RELEASE=release_226_tail.RELEASE_VERSION` and
`FEED_PREVIOUS_RELEASE=release_226_tail.PREVIOUS_VERSION` only for individually
reviewed current-release tests, signed assets/feed entries/receipts and their
recomputed hash descriptors. No blanket historical version replacement or
production allowlist change. Legacy2.2.2,2.3.4 catalog through060, actual previous
process2.3.3/2.3.4, immutable059-only hash and rejection before external operations
remain. Original security-removal, drift, ordered ledger, quiescence, rollback,
ACL, hash, deny/reopen and no-external-action assertions remain.

Two added regressions reject obsolete signed release2.4.0 and wrong previous
feed2.3.4, including the latter with its descriptor bytes/hash rebound. Semantic
identity rejection is therefore still required independently of file hashing.
No product regression was demonstrated in these60. The private helper's
unsupported-version fallback is not a demonstrated public exposure: CLI choices
restrict release, `apply_plan` rejects unsupported backup release before mutation,
and `_deploy_restart_readback` has only that production caller. Changing private
helper behavior is outside this fixture repair, not a reason to broaden guards.

Final bounded module: **226 passed,0failed/error/skip,2.703s pytest suite time**
on Linux Python3.13.7. Deployment/SSH boundaries are mocked; real shell contracts
use local Bash. No production operations. Independent reviewer
`/root/independent_failure_review` checked cause groups, final assertion/security
scope and exact226-case JUnit: no blocking issue. Remaining reproduced module
failure ledger is empty. Historical206 identities without raw records remain
unknown; unrelated A/B/C, native Windows shell/DPAPI/GUI and full repairedC remain
unexecuted. This result is not release qualification.

Current retained collection: **A6,947/B971/C734 =8,652** (plus2 opt-in experiments).
A-ready6,935 +real oracle3 +Nginx9; C Windows720/Linux14. Deployment profile now
230 nodes including the unchanged four PostgreSQL seal contracts; only its226
mocked/shell deployment nodes executed here. Updated exact plan lives in
`scripts/cloud_test_selection_plan.json`. Final clean same-identity collection
and strict disjoint accounting remain mandatory before paid execution. The
staged timeout/cost bounds in CLOUD_AB_STAGED_QUALIFICATION remain unchanged;
no paid batch is authorized and actual budget/quota is still unverified.

## Minimum legitimate SQLite oracle input

This is input specification, **not an upload request**. The parent is asking
whether a legitimate sample exists. Do not access production or manufacture one.
One genuine historical CostFlow database, or an audited sanitized relational
cohort derived from it, can serve the three retained oracle tests. It needs no
credentials or personal machine development. Provenance must identify source
format/version, consistent snapshot and transformation, without publishing
private paths or original identifiers. The fixture remains external to Git.

The schema-only reference `/workspace/costflow-deploy-followup-20261001/oracle-schema-reference.json`
records exact current column/types/keys generated by `Database` on an **empty**
metadata database (schema_meta version37). It contains zero source records and
is not real data, a fixture or oracle-pass evidence. Genuine older schema may be
accepted if the application's migrations can safely upgrade its isolated copy;
do not stamp version37 onto incomplete or hand-built tables. Preserve the
original schema_meta/migration state and inspect migrated copy before use.

Required read families after migration and their relevant columns:

| Family | Fields/invariants consumed |
|---|---|
| `flow_transactions` |Unique nonempty record_key/source_key; deterministic imported_at/source_row order; canonical source columns including amount, split amounts, cost/project tokens, details and recognition ID/name/state/method/score |
| `cell_state` |record_id,column,value,is_user_modified; effective source, include-in-dynamic and vendor-recognition overrides linked to the retained flow identity |
| `split_rows` |Unique row_id; record_id/record_key; parent_row_id,level,sort_order; project/code/amount/basis/warnings/manual flag and persisted recognition fields; complete retained hierarchy |
| `cloud_cost_code_dict` |org_id,code,description/desc_zh/scope_en/scope_zh,level,sort_index,is_deleted; referenced code definitions and hierarchy |
| `cloud_project_master` |org_id,project_id,project_number,project_name,raw_json.parent_id,is_deleted; parent closure and aliases used by recognition |
| `cloud_vendor_master` |org_id,vendor_id,vendor_number,vendor_name,is_deleted; IDs and matching names consistent with flows/contracts |
| `cloud_contract_ledger` |id,org_id,contract_name,vendor_name,project_id,contract_amount,signed_date,contracting_method,is_deleted; retained matching semantics |
| `cloud_contract_ledger_lines` |id,contract_id,scope_cost_code,split_amount,created_at,is_deleted; every referenced parent contract |
| `cloud_contract_row_overrides` |org_id,row_id,contract_ids_json,is_deleted; each retained row and contract relationship |
| `schema_meta`, `settings` |Authentic schema migration metadata; settings table can be empty after sanitization when explicit offline environment is set |

The oracle queries masters/contracts under `org_id='local'`; other org rows do
not automatically participate. Do not reinterpret an arbitrary cloud tenant as
local without an explicitly documented complete transformation. `Database`
migrates the copied file and may create empty missing tables; merely finding
these table names is not evidence of genuine or semantically complete data.

Literal test minimum is at least one genuine source record, positive monetary
cell count, deterministic snapshot equality, a detected planted difference and
successful automatic full/subset replay. Empty masters/contracts/manual tables
may be valid if the source cohort genuinely has no such relationships. They
cannot establish coverage of those features. There is no required40k scale for
these oracle assertions; sample breadth and covered recognition/manual cases
must be stated rather than implied. Reject snapshot `!ERROR` view markers in
qualification review; their equal encoded message lengths can otherwise compare
as equal. Sync replay's cache-vs-fresh comparison is diagnostic-only, not a cache
parity assertion.

Identity is relational, not just a copied integer: loader computes record_id
from record_key, with source_row fallback for legacy data. Changing record_key
requires consistently remapping cell_state.record_id, split row IDs/parent links,
row-contract overrides and every retained dependent identity. Prefer keeping
approved opaque keys; if keys embed confidential identifiers, document and
validate a complete remap. Keep uniqueness, order, levels, tombstone/manual
flags, null/empty distinctions, signs, monetary precision and split rules.
Preserve project/vendor aliases, cost hierarchy and matching classes; recognition
uses text, so replacing names or descriptions arbitrarily can change behavior.
Do not claim anonymization preserves semantics without original/sanitized
comparison under an approved canonical identity/text mapping.

## Sanitization without credentials or unrelated confidential content

A sanitized genuine subset can work. Keep a small real relational cohort, not
newly invented business rows. Work on an owned copy using SQLite backup for a
consistent snapshot; retain source hash privately plus sanitized output hash,
provenance/counts and a transformation manifest. Original must stay unchanged.
No sample was processed or uploaded in this task.

Use a **table and field allowlist**, not a token-name blacklist. Export only the
oracle families and their relationship closure; preserve schema while leaving
unrelated budgets/reports/audit/cache/queue/session/user/private-financial tables
empty as appropriate. Clear all settings values: DSNs, API URLs, service/JWT keys,
OAuth/access/refresh tokens, credentials, account IDs, cookie/browser profile
references and DPAPI encrypted payloads are not required. Explicitly set
`COSTFLOW_BUSINESS_API_READ_MODELS=0` for all three tests and
`COSTFLOW_RUN_REAL_DB_ORACLE=1` for replay; settings then need no local recovery
flag. No cloud login, browser cookies, draft decryptor or security setting change.

Remove attachment/download/preview URLs and files, source_artifact_path and
local machine paths; omit unused remark/raw_json content, keeping only required
project-parent metadata and any calculation-relevant fields. Descriptions,
payer/payee, project/vendor names, numbers and addresses may be calculation or
matching inputs: pseudonymize consistently across flow/masters/splits/contracts
and preserve relevant recognition/splitting semantics, or choose an approved
cohort without sensitive content. If that is impossible, do not promise an
anonymous full-semantic fixture; document the reduced coverage or keep the
sensitive sample in an explicitly approved isolated environment.

Deleted values can remain in freelist/WAL/pages. Produce a new sanitized compact
file (for example SQLite VACUUM INTO after approved copy sanitization), close it,
verify integrity_check/foreign_key_check and application-level parent/key closure,
and scan all exported TEXT/BLOB/JSON fields plus paths for remaining secrets.
PK/FK checks alone do not cover this schema's logical relationships. Do not
upload original WAL/SHM, dumps, stdout with row IDs/amounts/diffs or JUnit captured
business text. Retain only approved sanitized evidence and hashes/counts.
Compare original/sanitized record/link counts and mapped snapshots/calculation
outcomes in the authorized source environment; absent such comparison label
semantic preservation unverified. No sanitization or original-data access is
authorized merely by the existence question.

## Historical alternatives and current PostgreSQL authority

Current cloud workflow makes PostgreSQL the sole shared-business authority.
The present desktop SQLite may contain device settings only; its existence does
not imply retained flow rows or a valid legacy oracle sample. Provider backups
or existing verified exports are PostgreSQL recovery authority, not SQLite
oracle inputs. Never import SQLite as newer truth, revive shipping fallback or
seek production access for this qualification.

Legitimate historical alternatives to look for, only if already available and
authorized: a pre-cloud CostFlow SQLite backup; an existing diagnostic snapshot
whose `scripts/phase9_collect_diagnostics.py::_snapshot_database` used SQLite's
backup API; or the genuine original database associated with a historical
migration inventory/export. The diagnostics collector has a raw file/WAL fallback;
that fallback needs separate consistency verification and its bundle may contain
private values. Do not request or upload the whole diagnostics bundle.

Existing `cloud_migration_export_bundle.py` exports JSONL with manifests/hashes,
not a ready SQLite oracle. It excludes local-cache classes, so a historical
bundle may omit persisted split rows and is not automatically complete. An
owner-authorized reconstruction from genuine historical exports could become
an explicitly transformed fixture after schema/identity/closure validation;
there is no reviewed turnkey JSONL-to-oracle conversion here. It cannot recover
omitted fields, decisions or cache history. Current PG dump/JSONL/raw source
export converted to SQLite is likewise a new transformed dataset and narrower
legacy-adapter exercise, never proof against the same historical desktop
snapshot. Existing PostgreSQL recovery/C tests remain the appropriate current
cloud restore/migration evidence. If no genuine SQLite sample remains, disclose
the three oracle coverage gaps and choose a separately designed PG qualification
later; do not silently skip or fabricate replacement evidence.
