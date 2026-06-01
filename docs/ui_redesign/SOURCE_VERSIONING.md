# Source Versioning and Incremental Import

This document defines Speed Lark, Payment Lark and Ramp version records,
client-side automatic download, row-level differences, overwrite prompts and
rollback.

## Design Goal

When user A refreshes a source, user B should learn that a newer source version
exists. B should then automatically download from the original Lark/Ramp website
in the background instead of downloading full source rows from Supabase.

This reduces Supabase storage and bandwidth costs.

## Cloud Cost Decision

Default:

- Sync source version metadata.
- Sync row fingerprints and difference summary.
- Sync user edits, mappings, audit and conflicts.
- Do not sync full source rows or full exported workbooks.

Optional future mode:

- Admin can enable cloud source storage if website rate limits or user access
  problems make client downloads unreliable.

## Version Creation

After source refresh or manual import:

1. Normalize each analyzed row.
2. Build `record_key`.
3. Compute `row_hash`.
4. Compute artifact hash.
5. Compare to previous local version.
6. Write `source_version_records`.
7. Write `source_row_fingerprints`.
8. Write `source_import_versions`.
9. Sync version metadata to Supabase.

## Version Identifier

`version_id` should be deterministic when possible:

`{source_key}:{artifact_hash_prefix}:{yyyyMMddHHmmss}`

If a source website exposes an export timestamp, include it in
`source_updated_at`.

## Row Difference Rules

- New `record_key`: insert.
- Existing `record_key` with different `row_hash`: update candidate.
- Old `record_key` missing from new version: missing candidate, not deletion.
- Same `record_key` and same `row_hash`: no-op.

## Incremental Import

Only insert new rows and update changed rows.

For changed rows:

1. Compare field by field.
2. If target field was not manually edited, apply source change.
3. If target field was manually edited, create overwrite prompt.
4. Record old value for rollback.

## Manual Edit Overwrite Prompt

When source data changes a user-edited field:

Options:

- Keep local user edit.
- Accept source value.
- Save source value as a new version/alternative note.

Prompt displays:

- Source field.
- Previous source value.
- New source value.
- Current local edited value.
- Editor.
- Edit timestamp.
- Source version id.

## Rollback

Rollback can target:

- One source version.
- One source key.
- One import batch.
- One record key.

Rollback writes a new audit entry. It does not delete historical version rows.

## Client Detection Flow

On app startup or sync:

1. Pull latest `source_version_records`.
2. Compare with local imported versions.
3. If newer version exists, start background download.
4. If login/session is missing, prompt user to login.
5. Download source file.
6. Analyze with unchanged legacy transformer.
7. Run incremental import.
8. Prompt on manual edit conflicts.
9. Refresh views.

## Safety

- Missing rows are not deleted automatically.
- Source full rows are not uploaded to Supabase by default.
- Sensitive credentials are never stored in Supabase.
- Fingerprints cannot reconstruct full source text.

## Tests Required

- Insert-only version.
- Update-only version.
- Mixed insert/update/missing version.
- Manual edit overwrite prompt.
- Rollback one version.
- B-client detects A-client version metadata.
- B-client download failure leaves local data unchanged.
