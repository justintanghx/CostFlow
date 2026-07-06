# CostFlow i18n / bilingual export completion audit

Date: 2026-07-05

This document audits the current worktree against the original
"CostFlow 英文界面与双语 Excel 导出实施计划" at requirement level. It does
not redefine success; it records what is proven, what is only partially proven,
and what remains unverified or intentionally not executed in this window.

## 1. Preconditions

| Requirement | Current evidence | Status |
| --- | --- | --- |
| `docs/ARCHITECTURE_REFACTOR_HANDOFF.md` exists | file present in current tree | proven |
| `docs/FEATURE_MAP.md` exists | file present in current tree | proven |
| `docs/architecture/feature_map.json` exists | file present in current tree | proven |
| `docs/architecture/direct_sql_allowlist.json` exists | file present in current tree | proven |
| `docs/architecture/duplicate_paths.md` exists | file present in current tree | proven |
| `docs/architecture/test_coverage_index.md` exists | file present in current tree | proven |
| Block if architecture window incomplete or `check.ps1` not passed | current tree contains the handoff docs, but `check.ps1` was intentionally not run in this window | partial |
| Do not modify `costflow/integrations/legacy_lark_ramp_transformer.py` | file untouched in current worktree | proven |

## 2. i18n surface map

| Requirement | Current evidence | Status |
| --- | --- | --- |
| `docs/architecture/i18n_surface_map.md` exists | file present in current tree | proven |
| All Feature Map feature ids have surface-map rows | enforced by `tests/test_i18n_surface_scan.py::test_surface_map_covers_all_feature_map_features` | proven |
| Surface map distinguishes `system_text / business_data / user_input / source_data / diagnostic_only` | classification rules and full-scope table present in the document | proven |
| Translation only applies to `system_text` | reflected in surface map policy and current runtime scan approach | partial |

## 3. Core i18n mechanism

| Requirement | Current evidence | Status |
| --- | --- | --- |
| `costflow/i18n_strings.py` is the single string source | current implementation continues to route through that file | proven |
| Dynamic UI text uses template translation instead of mixed Chinese assembly | direct fixes exist in `costflow/services/uitext.py` and `costflow/app/main_window.py`; covered by `tests/test_uitext_i18n.py` and targeted smoke | partial |
| `services/uitext.py` only translates non-editable display text / placeholders | current implementation pattern follows that boundary; no contrary evidence in this window | partial |
| Runtime language switching only retranslates chrome, headers, tabs, buttons, and prompts | broad smoke coverage exists, but not a whole-product proof | partial |

## 4. User-visible UI coverage

Authoritative feature-by-feature proof state lives in
`docs/I18N_EXPORT_AUDIT_20260705.md`.

Summary:

- `current-wave proven`:
  - `payment_view`
  - `metrics_view`
  - `project_budget`
  - `reports_snapshots`
  - `download_export`
  - `ai_document_intel`
  - `translation_i18n`
- `partial proof`:
  - `project_master`
  - `vendor_master`
  - `recognition`
  - `source_import`
  - `split_cache`
  - `cost_summary`
  - `project_info`
  - `cost_code_view`
  - `supplier_view`
  - `contract_ledger`
  - `off_process_cost`
  - `permissions_accounts`
  - `sync_conflict_audit`

Conclusion for the original requirement "all user-visible system Chinese is English":

- strong current-wave evidence exists
- full product-wide proof does not yet exist

Status: partial

## 5. Bilingual Excel export

| Requirement | Current evidence | Status |
| --- | --- | --- |
| Export language chooser exists | `costflow/app/main_window.py` export language picker path + export tests | proven |
| Export defaults to current UI language but allows explicit override | covered by export wiring/tests | proven |
| Only system text changes between Chinese and English exports | current export tests verify sheet/header/system text changes while business values remain stable | partial |
| Export restores UI language/state after temporary export-language snapshot | export wiring/current-view/project-hierarchy tests cover restore behavior | proven |
| Canceling language choice writes nothing and leaves UI language unchanged | covered by export wiring tests | proven |
| Failure prompt uses current UI language instead of failed target language | targeted export wiring coverage exists | partial |

## 6. Tests required by the plan

| Requirement | Current evidence | Status |
| --- | --- | --- |
| Extend `tests/test_i18n.py` | file modified in current worktree | proven |
| Extend `tests/test_uitext_i18n.py` | file modified; current result `11 passed` | proven |
| Add English-mode visible-text scan against surface map | `tests/test_i18n_surface_scan.py` exists and is active | proven |
| Extend runtime language-switch smoke | `tests/test_mainwindow_smoke.py` contains English-mode smoke assertions; targeted rerun `3 passed` | partial |
| Extend bilingual export tests | export-focused suite rerun `41 passed` | proven |

## 7. Quality gate

| Requirement | Current evidence | Status |
| --- | --- | --- |
| `python scripts/gen_docs.py` | passed in current window | proven |
| `python scripts/gen_docs.py --check` | passed in current window | proven |
| `powershell -File scripts/check.ps1` must pass | intentionally not run in this window | not executed |

## 8. Commit / branch state

| Requirement | Current evidence | Status |
| --- | --- | --- |
| Current worktree can be safely committed as-is | detached HEAD at `2e4d409`; no target branch selected; mixed long-running i18n diff still open | blocked for this window |

## 9. Audit conclusion

The most accurate current-state conclusion is:

1. The implementation is substantial and the current-wave automated evidence is
   strong.
2. The requested bilingual export behavior is strongly evidenced for the tested
   export paths.
3. The plan is **not yet fully proven complete** because:
   - several feature areas remain `partial proof`
   - `scripts/check.ps1` was not run
   - the Windows/Qt post-pytest nonzero-exit anomaly is still unresolved
   - the worktree is detached and not ready for an automatic final commit
