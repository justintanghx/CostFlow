# Production recovery coverage: evidence and remaining gaps

2026-10-16 documentation-only index. `ready=false`,
`execution_supported=false`, `production_restore_accepted=false`.
These are this index's disposition, not new fields in the closed coverage schema.
No production access, backup, transfer, restore, test execution or deployment was
performed to write it. The designated production observer owns any later bounded
read; this index grants no operation or access.

## Reuse the existing contract

Use [recovery_coverage_manifest.template.json](recovery_coverage_manifest.template.json)
without adding fields, filling unknown hashes, or turning declarations into proof.
Its null bindings, `readback_verified=false` and incomplete capture/transfer
fields deliberately prevent admission. The existing
[validator](../scripts/staging_restore_binding.py#L230) distinguishes a valid
coverage contract from authentic capture and production acceptance.

The exact review baseline is generator commit
`12282c3df25372aa21cd85d4205033948f4fd499`, tree
`f16ab1abc104c9e0ddb1f7e56d9ef1298d375dd9`:

| Original path | Bytes | SHA256 |
| --- | ---: | --- |
| `docs/RESTORE_PORTABILITY_PREPARATION.md` | 97639 | `40f4544e2c29fccdcc648b0b4cbae0cfe717cfbb024edd6075ae6257a7c07eaa` |
| `docs/recovery_coverage_manifest.template.json` | 2071 | `b0e2cdd9a51f33904120274f2b0ba10dded1c6c7d7ea4afbda0b603004e30250` |
| `scripts/staging_restore_binding.py` | 37744 | `4ca87c54f13ef1ec99a53953712981c789f15c5b16f1b6d51beef7f8fbe0d390` |

This documentation branch starts from reusable-profile commit
`510ce0878bdd02e1be0260ed3758770454ad00d3`, tree
`b585b5a58afec46f27bc8cad03941ac643839495`. Frozen backend
`bdc6a15d7cf2f55bb97d75b85010bb2df6058a07` and prerequisite
`362cbda2eb13ea7164841e2ff55e139aa91c5f3c` remain separate identities.
The deployed business line identified in the task as 01841/d934 is not this
profile's whole-image identity. Its actual ordered Compose and external material
references must come from that line's retained handoff, not an archived template.

## Evidence levels

- **Synthetic verified:** accepted historical component results cover the
  declared synthetic three databases, globals, sequences and six file members.
  The clean-path result and public runtime-export build are additional bounded
  evidence. None is rerun or promoted to production coverage here.
- **Code/configuration only:** source defines a producer, validator, reference or
  test. This does not establish installed-script parity, actual contents or custody.
- **Actual observed projection:** bounded production metadata/static observations
  forwarded by the designated observer through the parent. This layer does not
  establish payload contents, runtime coverage or recovery readiness.
- **Production unknown:** no independently bound complete production evidence is
  available for the requirement in this index. Unknown does not mean absent.

## Actual evidence projection 2026-10-16

The parent supplied only the approved nonsecret projection below. This task has
not received or independently read/hashed either original identified here:

- Safe summary schema `costflow.backup-coverage.safe-summary.v1`, observation
  window `2026-10-16T16:13:17.015229Z` through
  `2026-10-16T16:23:54.935996Z`, 10321 bytes, forwarded SHA256
  `462c4b6be7216ffd4ec09a2fde8a181236b43a26118892ea34b78d89e2b58370`.
- Referenced `topology-v2` original: 21137 bytes, forwarded SHA256
  `0a09fd509865557c3b517bf378cfb10f2b0a8ef6add9a55ea23721be67dbfe65`.
  Its per-file hashes/content are not supplied here and must not be invented.

| Observed subject | Approved actual projection | Limit / remaining evidence |
| --- | --- | --- |
| Installed main backup script | 989 bytes, SHA256 `67892ba789ed7bb5a8d7db828f7f913888ccc8c970de6d3a0289626022df6621`; static `pg_dump` of `postgres` without schema/table filters. Different bytes from the repository version. | Static command scope is not a successful execution or complete backup proof. Do not replace installed identity with the repository candidate hash. |
| Installed second backup script | 523 bytes, SHA256 `aa1c41a3d8071000eefcbb2d361135925fd9c0a496e0d1b745fb31fe868e5c08`; static unfiltered `pg_dumpall` declaration. Both backup scripts contain `pipefail` and temporary naming/rename. | Runtime scope, complete globals/database coverage and error handling outcomes remain unproved. |
| Schedules and local backup metadata | Root system cron literal `0 * * * *` for the main script; ubuntu cron literal `0 3 * * *` for the second. Main hourly/daily metadata updated around `2026-10-16 16:01 UTC`, approximately 186 MB; second compressed SQL approximately 182 MB, mtime `2026-10-15 19:01 UTC`. | Timezone was not rechecked; cron literals are not asserted to be UTC schedules. Only stat metadata was read: no payload, complete hash, decode or restore. Approximate sizes are not exact artifact bindings. |
| Non-template database visibility | `postgres` and `_supabase` were connectable. Another historical rollback database was not connectable; its identifier is intentionally omitted. | A `pg_dumpall` declaration does not prove that this database or complete globals were captured. Full required scope, capture boundary and artifact coverage remain unknown. |
| Installed uploader | 480 bytes, SHA256 `3af85ba4f7821de4967ffb20970d1338c33491fe7ac5c0019165bf40935aac75`; static target casing `CostFlowBackups`. | Remote alias and actual successful upload remain unproved. Repository default casing differences remain a static risk, not evidence of production misrouting. The designated observer's OneDrive metadata result is pending; do not record success. |
| Fixed topology inventory | Ten selected services running, 12 binds and one named volume. Hashes were obtained for 27 distinct Compose files without disclosing file contents; the business three-service ordered chain has 25 entries. | This was a fixed inventory, not a full-daemon scan. Refer only to the topology original above; no individual path/hash or complete deployment content is inferred. File/object backup inclusion, secret custody and certificate references remain unknown. |

The source observation performed no backup, upload, restore or production
mutation, and returned no dump or credential body. `recovery_ready=false` remains
the actual summary's disposition; this index also remains not ready. The limited
Auth oracle cannot show that a dump is free of secrets. Historical observations
are not refreshed by adding this section.

### Bounded follow-up projection 2026-10-16

The parent subsequently supplied the approved projection of
`costflow.backup-coverage-followup-summary.v1`, assembled
`2026-10-16T16:46:38Z`, 3683 bytes, forwarded SHA256
`19e32642edc9a9a0d57fc4f598ad4eceb86e2b65383ad04d1915dd08e243d4d8`.
This task has not received or read that original or the three receipts below.
These later bounded observations qualify the earlier pending/stat-only entries;
they do not rewrite what was observed in the earlier window.

| Subject | Approved follow-up fact | Proof boundary and receipt identity |
| --- | --- | --- |
| A: Latest completed main daily backup | Compressed artifact 186082162 bytes, SHA256 `dbf3f8c3b3e1b9a69a6d6fd24f30eb01400c4f2004e2729af6a7cc91fa266b95`. Pressure gate passed and before/after stat remained stable. `zstd` exited 0 in 7.883 seconds; 5114422667 expanded bytes were streamed directly to discard. | Establishes compressed-stream integrity, not DB restore, content coverage or independent recovery readback. Original integrity receipt: 1160 bytes, forwarded SHA256 `6cd3258f84dffd2a7d584e2ac9a553278620eb3def8b411b687fb56cb4bf2e7e`. |
| B: Two exact remote metadata observations | Only the latest hourly and daily object categories at the declared OneDrive destination were queried. Both tool calls returned rc0, empty stderr and JSON value `null`; result `not_observed`. Object keys/paths are intentionally omitted. | Raw rclone output and HTTP status were not separately preserved. This does not prove HTTP404, absence or upload failure; latest successful upload remains unproved. Original remote receipt: 1426 bytes, forwarded SHA256 `a9c15d3af2c1a4a6dac68c3cd8b70e9e4d08296b45857683de087acfbf570ffc`. |
| C: Limited upload-schedule inspection | Within only three fixed scripts, root and ubuntu crontabs and one existing system cron file, no explicit automatic upload invocation was seen. Another system line only assigned `RCLONE_CONFIG`, without a call or implicit shell-init variable. Main root hourly and secondary ubuntu03:00 schedules were unchanged; timezone remains unverified. The standalone uploader statically contains one `rclone copy` and two `delete` calls; it was not executed. | This does not establish absence of other systemd/timer/wrapper/external scheduling or successful upload. Original schedule receipt: 2798 bytes, forwarded SHA256 `6cf8286d58a039967e40afe234f0a00d6034908e73da8f6241b878e9148f9144`. |

`recovery_ready=false` is unchanged. The smallest future sequence is: a stable
completed artifact; existing lawful key custody, encryption and permission
checks; explicit owner activation of an upload with no deletion; then exact
remote integrity readback. Separately verify authorization before any actual
secret transfer, credential operation or cron change. Do not blindly run the
existing delete-capable uploader. No uploader or scheduler is implemented here.

## Exact mapping to the existing coverage template

Complete production coverage for all rows below remains unknown. The bounded
actual observations above refine installed-route/topology facts only. References
below are to existing source, not proof of installed parity or successful backup.

| Requirement and existing source | Template location | Evidence now | Minimum missing evidence/artifact |
| --- | --- | --- | --- |
| Every database, DB metadata, migration ledger and sequences. [Scope](RESTORE_PORTABILITY_PREPARATION.md#L344); legacy [dump command](../admin_service/backup.sh#L189). | `databases.*`, `capture`, `oracle`; coordinated sequence descriptors when that capture mode is selected. | Synthetic three-DB restore/full manifest; forwarded static installed-script and partial DB visibility observations above, with runtime coverage unproved. | Full required DB inventory, full per-DB custom dumps/hash/bytes, owners/ACLs/settings, actual migration checksums and independently captured expectations. Establish the common capture boundary and fenced non-MVCC sequence values. A single `postgres` dump does not close other DBs. |
| Cluster globals, roles, memberships, settings and tablespace mappings. [Contract](RESTORE_PORTABILITY_PREPARATION.md#L345). | `components.globals`, scope inventory and independent globals oracle. | Synthetic globals/permissions readback. | Private actual globals artifact and reviewed bootstrap-compatible role/tablespace mapping with independent readback. Retain the original; do not blindly execute it over bootstrap roles. |
| Auth/MFA, sessions and provider migration state. [Current limited account probe](../scripts/phase9_capture_business_restore_expected.py#L1295); [full gap](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#L131). | Actual DB scope, `capture.scope_inventory_sha256`, reviewed per-DB oracle, `components.configuration`. | Synthetic UUID and MFA type/status probes; code/configuration only for full Auth. | Full required Auth schema/data and provider ledger, separately controlled key/config references, approved target login/MFA/session readback. UUID/factor-status hashes do not prove password, TOTP secret or refresh-session recoverability. |
| Storage, external objects and attachments. [Contract](RESTORE_PORTABILITY_PREPARATION.md#L348); vendor [file backend mount](../deployment/server-reference/vendor/supabase/docker/docker-compose.yml#L392). | `components.files`, `components.attachments`, scope inventory and file epoch. | Synthetic six-file content/mode/owner readback, not production object coverage. | Actual backend and DB-reference-to-object/version inventory; payload bytes/hash and ownership or object version readback. DB rows, URLs and attachment-presence flags are metadata, not object content. Absence requires an independent positive inventory, not an absent container. |
| Effective configuration and persistent files. [Contract](RESTORE_PORTABILITY_PREPARATION.md#L346); [binding fields](../scripts/server_rebuild_reference.py#L735). | `components.configuration`, `components.files`, capture scope/control-plane bindings. | Source definitions and synthetic file staging. | Actual ordered Compose/overlays, argv, mounts/volumes, Kong/pooler/startup files, owner/mode/hash and reviewed target paths. Include external read-only material references where deployed. Do not substitute a live PGDATA tar or overwrite the deployed line with a reference template. |
| Environment and secret references, including non-public DB state. [Name-only binding](../scripts/server_rebuild_reference.py#L741); [AI secret-bearing table declaration](../ai_gateway/store.py#L60). | `components.configuration`, actual DB scope, `private_transfer`. | Keys/reference mechanisms in code only; production key custody/usability unknown. | Record names and private secret-file/store/custodian references only, with separately recoverable custody. Examples are `JWT_SECRET`, `POSTGRES_PASSWORD`, `SMTP_PASS`, `VAULT_ENC_KEY`, `BUSINESS_DB_DSN`. A locator is not the key. Actual dumps may contain password hashes, tokens or provider keys; no such payload belongs in this index, Git, images or public review files. Non-public schemas need their own reviewed oracle. |
| Container/image/runtime definitions. [Exact service/image contract](../scripts/staging_restore_binding.py#L350); [source template](../scripts/server_rebuild_reference.py#L733). | `services`, `components.image_inventory`, `components.configuration`. | Explicit component profile and runtime-export verified; production deployment handoffs are separate point-in-time evidence. | Complete actual service set, image ID/digest/platform/source plus effective configuration, startup dependencies and one verified rollback set. Public runtime-export is a material image, not a replacement worker or production image. |
| TLS certificates and private-key continuity. [External TLS requirement](RESTORE_PORTABILITY_PREPARATION.md#L347). | Scope inventory, `components.configuration`/`files`, separate custody references. | Code/documentation only. | Public chain/domain/expiry and renewal/configuration references; private-key custody and later private usability proof. A public CA certificate does not reconstruct a server private key. No private key is read or exported for this index. |
| Rollback/cutover and retained state. [Existing gates](RESTORE_PORTABILITY_PREPARATION.md#L495). | Scope inventory and existing deployment/recovery review, not a new coverage-schema flag. | Operational code/contract only for complete production recovery. | Exact preceding images/configuration, DB compatibility or verified maintenance clone, writer-stop/start order and accepted cutover checks. After writes reopen, image rollback does not undo business data; preserve state and use separately reviewed reconciliation. Preserve consumed guards/attempts. |
| Backup route, encrypted offhost copy and custody. [Backup](../admin_service/backup.sh#L135), [uploader](../admin_service/onedrive-upload.sh#L25), [readback code](../admin_service/backup.sh#L113). | `capture`, `private_transfer`, `retention`, scope inventory. | Repository code/tests plus forwarded installed-script hashes, cron literals and stat metadata above; installed main-script parity is known not to match this candidate. | Effective timezone and successful capture, exact remote alias/destination, ciphertext bytes/hash/readback, separate decrypt custody and quota/retention evidence. Uploader target casing alone does not prove the actual route or successful offhost copy. Do not execute backup/upload scripts for discovery. |

See the existing [capture/epoch requirements](RESTORE_PORTABILITY_PREPARATION.md#L313)
and [owner evidence sequence](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#L75).
Different per-DB snapshots require a reviewed common boundary; sequence values and
mutable object/configuration state are not automatically protected by one DB's
MVCC snapshot. A hash-bound declaration alone cannot establish its own authenticity.

## Existing tests: static inventory, not a new run

The following exact nodes already cover the key admission and non-promotion
contracts. Parameterized case IDs are deliberately not invented or expanded.

| Existing module | Relevant existing node(s) | Contract, not production proof |
| --- | --- | --- |
| `tests/test_recovery_coverage.py` | `test_coverage_contract_cannot_claim_external_or_production_acceptance`; `test_coverage_hash_tamper_symlink_and_inert_template_fail`; `test_source_artifact_declarations_cannot_claim_their_own_authenticity` | Contract validation leaves external authenticity and production acceptance false; incomplete template rejects. |
| `tests/test_recovery_coverage.py` | `test_coordinated_capture_releases_boundary_before_long_dump_completes`; `test_coordinated_capture_fails_closed_on_missing_or_conflicting_facts`; `test_every_existing_component_requires_exact_observed_binding` | Coordinated boundaries and complete component binding. |
| `tests/test_phase9_capture_business_restore_expected.py` | `test_generation_keeps_one_snapshot_through_dump_and_oracle_and_binds_bytes`; `test_query_failure_never_renders_dsn_identity_uuid_mfa_or_policy` | Single-DB snapshot lifetime and safe failure. Does not prove all production Auth or other DBs. |
| `tests/test_backup_legacy_terminal.py` | `test_invalid_exports_never_publish_copy_or_rotate`; `test_copy_failure_is_nonzero_preserves_local_and_expired_archives`; `test_selected_existing_config_is_passed_without_exposing_values` | Legacy terminal/failure handling and reference-only configuration. |
| `tests/test_backup_encrypted_transfer.py` | `test_encrypted_copy_is_bounded_immutable_and_readback_verified`; `test_encrypted_transfer_never_reports_success_after_failure` | Transfer contract; not proof that the installed route or real key custody works. |
| `tests/test_server_rebuild_reference.py` | `test_checked_in_definition_validates_without_operational_readiness`; `test_generated_template_is_complete_inventory_but_cannot_resolve`; `test_cli_resolves_private_metadata_without_reading_target_env_or_invoking_docker` | Inert reference and incomplete-template boundaries. |
| `tests/test_server_rebuild_reference_materials.py` | `test_repository_material_matches_protected_manifest`; `test_source_audit_rejects_declared_build_input_drift` | Bound repository materials, not production parity. |

Static review found no concrete defect in these existing non-promotion contracts.
No business or test source is changed and no tests, component, build or production
operation is rerun for this documentation update.

## Smallest next steps

1. Attach existing safe evidence identifiers to the exact template locations
   above; keep missing fields null/false and the overall disposition not ready.
   Keep the 01841 production handoff distinct from this development profile.
2. Let the designated production observer return only bounded installed-route,
   scope, artifact and custody metadata under its own authorization. This agent
   must not take over that session, fetch dumps or read secret values.
3. Reconcile those facts against existing validators and tests. Add a narrowly
   scoped unit contract only if a concrete defect is found; synthetic success
   cannot replace absent production artifacts or grant restore authority.

Ordinary cloud development does not require the original batch/supervised
deployment contract. A non-supervised diagnostic does not qualify that contract.
Neither route is run or weakened here. No push, Actions or runtime change follows
from this index.
