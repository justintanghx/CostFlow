# CostFlow i18n Surface Map

This map is the translation-window boundary document for the post-architecture
refactor tree. It follows the feature seams declared in
[`feature_map.json`](feature_map.json) and exists to answer one question before
any string is translated:

`Is this user-visible text a system-generated UI surface, or is it business/user/source data that must stay verbatim?`

## Classification rules

- `system_text`: translate in English mode and bilingual Excel export.
- `business_data`: business master data or calculated business labels; keep
  original stored value unless a dedicated rendered label is produced by code.
- `user_input`: free text typed or edited by the user; keep verbatim.
- `source_data`: imported upstream text, attachment names, source workflow
  content; keep verbatim.
- `diagnostic_only`: logs, debug output, identifiers not intended as normal UI;
  do not treat as i18n coverage debt.

## Global allowlist

These categories are never bulk-translated:

- project name / supplier name / vendor name / contract name
- project number / vendor number / hidden UID fields
- Cost Code values, contract scope values, workflow status values from source
- attachment file names / URLs / source worksheet names / imported workbook text
- remarks, notes, custom-column values, AI extracted raw text, user edits
- diagnostic log lines, sync row ids, queue ids, conflict payload internals

## Feature surfaces

This table is the full-scope child map of `feature_map.json`. Every feature in
the Feature Map must have exactly one row here. The row does not prove the
feature is finished; it defines the translation boundary and the user-visible
system-text surfaces that must be validated.

| Feature id | Feature | Primary user entry | User-visible surfaces to cover | Translate | Preserve |
| --- | --- | --- | --- | --- | --- |
| `project_master` | Project master data | Project Info grid inline edit | Project Info grid headers, inline-edit button text, add/delete/import actions, mapping dialogs, validation prompts | `system_text` | project names, project numbers, custom values = `business_data` / `user_input` |
| `vendor_master` | Vendor master data | Supplier grid inline edit | Supplier grid headers, toolbar buttons, mapping dialogs, validation prompts | `system_text` | vendor names, vendor numbers, payee aliases = `business_data` / `user_input` |
| `recognition` | Project and vendor recognition | Project mapping adjust / manual recognition commit | mapping editor labels, confidence/state badges, confirmation buttons, restore-auto actions | `system_text` | recognized names, raw tokens, source payee/project strings = `source_data` |
| `source_import` | Source import and refresh | Manual source import or browser refresh | import help, file-picker prompts, column-mapping labels, refresh status text | `system_text` | workbook names, sheet names, imported cell values = `source_data` |
| `split_cache` | Split cache and split-row persistence | Load or edit that requires split recompute | split page buttons, batch actions, conflict/replace prompts | `system_text` | split amounts, row values, remarks = `business_data` / `user_input` |
| `cost_summary` | Cost summary | Cost Summary main view and scoped project drill-in | home-view button, scoped window title, summary filter dialog, footer labels, context-menu actions | `system_text` | project summary values, override values, custom-column cell contents = `business_data` / `user_input` |
| `project_info` | Project info view | Project Info grid display and editable profile fields | view button, headers, inline-edit prompts, area-type UI labels | `system_text` | project profile values, addresses, names = `business_data` |
| `cost_code_view` | Subject / cost-code analytical view | Cost Code view navigation and inline subject drill paths | grouped headers, right-click actions, detail dialog titles, footer labels | `system_text` | Cost Code values, subject descriptions, detail rows = `business_data` |
| `supplier_view` | Supplier analytical view | Supplier view navigation and supplier workbench actions | view button, headers, maintenance dialog labels, summary/footer text | `system_text` | supplier names, mapped payee values, notes = `business_data` |
| `payment_view` | Payment view | Payment analytical view | tab names, granularity labels, summary text, placeholder, export sheet names, chart titles | `system_text` | project names, Cost Code values, source payment values = `business_data` / `source_data` |
| `metrics_view` | Metrics view | Metrics analytical view and scope picker | tab names, filter button/menu, grouped headers, total-row label, export sheet names | `system_text` | project names, contract names, metric values, remarks = `business_data` / `user_input` |
| `project_budget` | Project budget workbook | Project budget import and workbook browse | workbook tab names, summary toolbar/filter labels, version-link label, footer text, label-strip helper text | `system_text` | recognized Cost Code value, imported workbook cells, budget line items, remarks = `source_data` / `business_data` / `user_input` |
| `contract_ledger` | Contract ledger | Contract ledger import and detail-line maintenance | view button, headers, import/mapping dialogs, right-click actions, export headers | `system_text` | contract names, scope values, amounts, supplier names = `business_data` |
| `off_process_cost` | Off-process cost | Off-process cost import and inline edit | view button, import/mapping dialogs, maintenance prompts, export headers | `system_text` | manually entered off-process row values = `user_input` / `business_data` |
| `reports_snapshots` | Reports and snapshots | Cost report generation and export | report tab names, report buttons, capture/generate/delete prompts, version-picker labels, export action labels, history dialog chrome, HTML section titles, chart titles/legends, Word wrapper titles | `system_text` | report titles typed by user, snapshot names from user, embedded business values = `user_input` / `business_data` |
| `permissions_accounts` | Permissions and accounts | Login, approval, edit gating, scoped workbench permissions | account menu, user info, role labels, permission dialogs, admin prompts | `system_text` | usernames, emails, org/user ids = `business_data` |
| `sync_conflict_audit` | Sync, conflict inbox, audit | Background sync badge, conflict inbox, explicit overwrite or adopt-cloud | sync badges, conflict dialog labels, rescue prompts, audit dialog chrome | `system_text` | raw conflict payload rows, queue ids, timestamps = `diagnostic_only` / `business_data` |
| `download_export` | Download and export | Attachment download, export workbook, export payment sheet | export menus, language chooser, all-project confirmation, export project picker, column picker, hierarchy folder chooser, save-complete/failure prompts, sheet names, grouped headers, total-row labels | `system_text` | exported row values, file names from source rows, attachment names = `source_data` / `business_data` |
| `ai_document_intel` | AI and document intelligence | Batch AI cost analysis and document-assisted extraction | AI buttons, quota/settings dialog, analysis section titles, result-status labels | `system_text` | extracted OCR text, AI suggestions, uploaded document names = `source_data` / `user_input` |
| `translation_i18n` | Translation and i18n | Translate selected cells and explicit-key runtime language refresh | language toggle, main-window toolbar and grid-bar button chrome, summary/status bars, placeholder text, menu chrome, dialog buttons, widget-owned retranslate methods | `system_text` | none; this feature owns translation infrastructure only |

## Coverage policy

- The table above is full-scope. No i18n completion claim is valid if a feature
  exists in `feature_map.json` but has no row here.
- A documented row is not itself proof of completion. Completion still requires:
  1. runtime English-mode scan and/or dedicated dialog/export tests for the
     feature's `system_text`,
  2. no untranslated Chinese outside the allowlist,
  3. bilingual export assertions where the feature participates in export.
- Features may be proven by an explicit-key surface registry seam, by dedicated tests,
  or by both. Until a feature's visible `system_text` is covered by one of those
  proofs, it remains verification debt even if its row is documented here.
