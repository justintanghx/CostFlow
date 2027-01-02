# CostFlow_X 版本演进

## 2.4.41

- Windows 维护版通过 GitHub Releases 分发。2.4.40 可在应用内获取增量更新。更早的客户端请先升级至 2.4.40。
- 保留 2.4.40 的业务逻辑、数据格式和签名证书。此次发布不需要数据库迁移。

## 2.4.40

- Windows 安装版可从 GitHub 检查更新、分段下载，校验分片和完整更新包后再交给原有更新器。
- 保留自定义更新地址。过渡期间，GitHub 清单暂时不可用时可从 COS 检查更新。校验失败时不会安装损坏的文件。
- 新增 GitHub 安装指南和下载脚本，支持断点续传和完整安装包校验。

## 2.4.39

- 历史费用和新增费用共用项目身份。地址变体归到同一项目，独立 Lot 和 Unit 保留完整层级。合同按现有父子核算选项归属。
- Payment 和 Speed 自动补取原单明细与链接。Ramp 手动导入共用项目、供应商和科目识别规则。
- 保留原单选定的费用科目，仅对能唯一对应的有效合同扣重。

## 2.4.38

- 减少离线业务视图的磁盘占用。全部视图、流程明细、搜索数据及筛选数据继续保存在本机。同一份业务数据重新打包后可直接沿用已有的本地增量。

## 2.4.37

- 重新打开总流程时，使用最近已核验的数据补收变更。客户端与云端核对完整结果后更新视图。
- Payment 和 Speed 定时同步在审批入账期间可以续约。提交时重新检查执行身份和来源授权。
- 多项目科目与费用类别读取按现有核算选项汇总。已关闭核算的项目仍可查看来源数据，并显示财务结果未计算。

## 2.4.36

- 简写地址后紧跟施工指令时，使用地址部分识别项目。原始付款说明、分项金额和独立 Lot／Unit 保留。

## 2.4.35

- 流程从本条付款明细的项目、工作内容、付款原因和备注中提取项目，保留项目证据的字段与明细编号。供应商注册地址和发票金额单独处理。
- 合同和流程共用项目目录、父子核算选项和未登记地址归并。多项目明细保留真实金额，无项目线索的费用归入无项目组。

## 2.4.34

- 后台按模板分页读取原生审批，保留完整表单和原始明细；审批撤销或内容变化时更新原流程。
- 同一项目和供应商的多笔付款共享合同科目余额。重新识别使用当前父子核算选项，并保留人工项目、科目和金额。

## 2.4.33

- 登录使用 2.4.26 的系统 HTTPS 连接方式。启动登录请求失败时显示登录服务提示。
- 登录后，导出使用当前范围的本地数据。流程搜索、列筛选与组合筛选从完整本地数据取结果。

## 2.4.32

- 每次启动须先登录才能查看业务数据。本次登录后即使断网，仍可查看本地数据。

- For future updates started in this version, allow local reconstruction of a verified software package to finish on slower disks after the incremental download completes.

## 2.4.31

- Prepare the standard grouped FLOW table and its full local search index when building the installer. A first open can use them while the business API is unavailable or updating.
- Reuse visible rows during mouse-wheel scrolling on Windows displays with fractional scaling.

## 2.4.30

- Build the desktop installer with the organization's full business data, including individual project, FLOW, budget and contract records.
- Keep verified data available for local viewing, searching and filtering after login while the network or the next publication is unavailable.
- Business calculations remain on the cloud server. Writes continue through the existing online permission checks.

## 2.4.29

- Request verified FLOW row deltas, project facts v3 and compact mutation receipts in the normal desktop profile. Deploy the matching API and projection worker before distributing this client.

## 2.4.28

- Reuse checked FLOW presentation and search data across opens and filters.
- Reconcile pending edits through the receipt endpoint supported by each deployment.
- Include the frozen contract client and retain its separate backend rollout requirements.

## 2.4.27

Status: source candidate, not yet published. The homepage and published metadata
remain at the immutable 2.4.26 release. Final-candidate Gate, signed build,
installed-client acceptance and publication are pending.

- Coalesce passive receipt polling and use compact receipt queries with the
  matching server endpoint. Preserve original uncertain requests and authority
  checks; never replay a mutation or infer success from missing historical scope.
- Avoid reinstalling an unchanged grid on permission renewal. Retry the guarded
  installed-ledger receipt transition when fresh, unchanged authority returns.
- Retain compact FLOW rows through verified cache reads, avoid redundant encoding
  and validation work, and reuse the complete same-generation filter display.
  These mechanisms do not establish a first-paint or whole-query latency gain.
- Yield between bounded display-search slices and await the complete verified
  FLOW base. Cancel stale scans and keep incomplete results unavailable for edits.
- Tolerate an already-deleted Qt worker during close/update stop-method lookup;
  continue cooperative shutdown for live workers without changing the UI layout.
- Preserve valid same-project/vendor allocation for partial and over-contract payments; do not invent missing contract-item amounts or erase unrelated base allocations for a local change-order ambiguity.
- Carry original project names through FLOW, financial summaries and payment labels; derive display labels from published allocation proof without changing financial authority.
- Rebuild reviewed source-contract mappings through recoverable imports while protecting current manual FLOW amounts, identified projects and cost codes. The opt-in SFH schedule remains disabled and is not production-qualified.
- Align hosted PostgreSQL C-lane selection with the retained routine lane, prepare
  the isolated budget-preview fixture, and retain explicit container ownership
  and immutable image requirements. This is test wiring, not production repair.

本节为未发布的源码候选，首页及已发布元数据仍指向不可变的 2.4.26。
最终候选 Gate、签名构建、安装版验收及发布仍待完成。

- 合并被动回执轮询，配套服务端使用紧凑回执查询；保留原始不确定请求与权限校验，不重放修改，也不把历史范围缺失推定为成功。
- 同权限续期不再重复安装表格；获得新的有效权限后，重试已显示台账的受保护回执终态，不改变界面布局。
- 已校验 FLOW 缓存保持紧凑行结构，减少重复编码与校验，复用同一代完整筛选展示；不据此宣称首屏或完整查询时延已经改善。
- 大表显示检索分片让出事件循环，等待完整已校验 FLOW 数据；取消过期检索，不允许用未完成结果执行编辑。
- 关闭或更新时，容忍获取停止方法期间已被删除的 Qt worker；仍等待活动 worker 协作结束。
- 同项目、同识别供应商的有效合同按既定规则分配阶段款和超合同付款；不编造合同缺失科目金额，也不因局部变更疑问取消其他基础费用归属。
- 原项目名称贯通 FLOW、财务汇总及付款标签；展示依据取自已发布归属证明，不改变财务权威值。
- 经审核的来源合同映射通过可恢复导入重建，保护当前流程人工金额、识别项目和科目；SFH 定时入口仍关闭，尚未完成生产接入资格。
- CI 的 PostgreSQL C 分区沿用常规门禁选择，准备独立预算预览测试库，保留容器归属和不可变镜像要求；不代表生产修复。

Contract rebuilding and the stated allocation/display corrections are verified on
isolated retained inputs, not applied to production and not a claim of complete
source-contract recovery/fidelity. Payment-source recovery and attachment HTTP
403 repair remain incomplete. No significant first-paint improvement or
performance percentage is claimed. The matching compact-receipt API and its
database migrations must be verified before distributing the client.

合同重建及上述归属、显示修正已在隔离保留输入中验证，尚未应用生产，
也不代表全部来源合同恢复与保真完成。Payment 来源恢复及附件 HTTP 403 修复仍未完成，
也未证明首屏显著加速。分发客户端前仍须核验配套紧凑回执 API 及数据库迁移。

## 2.4.27

候选版本，待正式发布。

- 普通管理员可预览飞书 SFH 合同，核对本次来源和当前台账后，确认可恢复的全组织替换。
- 合同导入后的历史流程重识别按项目、供应商和科目更新合同归属，保留有效的人工修改和人工清空。科目明细支持显示来源报价链接。
- 旧版本已保存的普通导入预览可以沿用原任务确认。

## 2.4.26

Status: candidate, not yet published.

- Make Lark the primary sign-in entry. Keep the existing native account/password flow under About for administrator emergency access.
- Hide the native CostFlow password-change action for Lark sessions; preserve it for native sessions.
- Refresh project type and cost-owner display without recomputing financial facts; matching API/client support verified grid deltas for Project Info and Cost Summary with safe full-response fallback.
- No account deletion, role changes or database migration is included.
- Local candidate only. Signing, publication and final release qualification remain separate.

## 2.4.25 (2026-11-09)

- Keep uncertain forward edits attached to their original targets instead of blocking verified project navigation.
- Preserve subject-view selection and scroll during a same-scope authoritative refresh.
- Includes the unreleased 2.4.24 profile fallback, duplicate-read and bounded read-recovery fixes.
- Full product Gate is explicitly waived, not passed. Complete snapshot downloads and real recovery on the other computer remain outside verified claims.

## 2.4.24

- Reuse the verified full Project Info refresh for its navigation directory,
  avoiding duplicate reads after project profile edits.
- Distinguish retained historical uncertain edits from the latest edit result;
  preserve receipt reconciliation and optimistic concurrency protection.
- Recover uncached views after temporary gateway failures with bounded backoff
  and low-frequency read-only probes; never replay business edits.
- Preserve verified OAuth name/avatar when directory fields are omitted. The
  matching server fix and a fresh Lark login are required for missing profiles.

## 2.4.23

- Show the verified Lark employee name in the account button and reuse the
  existing directory response for the account/sidebar avatar.
- Load the optional public avatar asynchronously with bounded size and timeout;
  clear it on account changes and retain the default icon if unavailable.
- No new OAuth scopes, credentials, business permissions or migration. The avatar
  requires the matching server profile fields; older servers retain the fallback.
- This client does not claim to contain the independent server deletion repair.

## 2.4.22

- Show actual cloud snapshot transfer byte progress when a response provides its
  total size; show received bytes without a fabricated percentage otherwise.
- Separate server waiting, download, revision/content verification and view
  preparation. Retain read-only protection until authoritative data is installed.
- Ignore progress from superseded scopes or generations. This desktop patch
  does not claim to include the independently deployed server capacity fix.

## 2.4.21

- Restore workbook-wide budget project matching, import scope selection and
  source-column/total review in one dialog, reusing the existing budget UI.
- Execute confirmed selections through bounded cloud-import groups; stop if
  server project, amount-column or source-total evidence differs.
- Preserve completed groups on later failure. This desktop patch does not
  include the unfinished source-synchronization changes or a server migration.
- Candidate only: signed package and publication remain pending.

## 2.4.20

Integrated source candidate; final product Gate, signed build, installed-client
acceptance and publication remain pending. Existing imported business data and
uncertain requests are retained.

- Follow verified project identities when restoring a legacy Workflow view,
  while preserving the original uncertain edit and its revision tokens.
- Display Cost Summary project names and business numbers from Project Info
  without changing internal identities or project ownership.
- Preserve the original local device-database startup exception for sanitized
  diagnostics. This diagnostic change does not establish login recovery.
- Distinguish unavailable import-permission verification from an explicit
  denial; both still stop import submission.
- Replace repeated COS package-body readbacks with bound local SHA256, server
  CRC64 and fresh object-identity checks. Keep signatures, channel locks,
  feed-last publication and explicit one-shot full verification boundaries.
- Align retained tests and operating documentation with the existing source
  budget authority and L1/L2 forecast rules; do not change financial amounts
  to satisfy obsolete L3 or child-wins expectations.

Budget interface acceptance and its code integration remain ordered after the
real 6146 preview, commit and server readback. Unverified JOB, memory mitigation,
login and contract-automation results are not claimed by this candidate entry.

## 2.4.16

Source candidate; signed build and installed-client acceptance remain pending.

- Encode non-ASCII import filenames as explicitly marked UTF-8 percent-encoded
  headers so contract uploads reach the server with their original filenames.
- Keep raw uploads on the same direct first-party route as the business API,
  preserving TLS verification and existing Lark intent and recovery guards.
- Deploy the compatible filename decoder before this client. An earlier import
  with an uncertain result must be reconciled by its original identity first.

## 2.4.15

Local client repair candidate; not a formal channel release.

- Allow verified Workflow and project cost-code reads while an earlier edit
  remains unconfirmed, provided no project identity is being changed.
- Preserve the original request, owner binding, account and revision checks,
  and read-only write fences. Do not replay or discard uncertain edits.

## 2.4.14

Local candidate; fixed-source release verification and signed build are pending.
No production recognition update or installed-client acceptance is implied.

- Reuse the researched name normalization and conservative matching boundaries;
  distinguish suggestions and ambiguities from confirmed supplier identities.
- Preserve literal names such as "nan" and "None" while treating missing values
  as empty; show the original payee when an automatic supplier match is unconfirmed.
- Restore suggested-match hints in the client, preserve manual ownership, and
  keep master-import identity decisions separate from flow-recognition priority.
- Bind policy-only recognition changes and precise compensation to the actual
  matcher bytes. Preserve source amounts and reject conflicting later edits.

## 2.4.13

Source candidate; release verification, signed build and installed-client acceptance remain pending.

- Allow a validated, unfiltered organization name directory to load read-only while an earlier write result remains unconfirmed. Do not follow a changed project scope or commit the new owner binding until the original guard resolves.
- Preserve the original pending request and idempotency key. Retain account, organization, request-generation, snapshot and write guards; show a specific read-only status instead of indefinite preparation.
- This repair does not replay historical financial commands, change amounts or ownership, or prove the current cloud catalogue is complete.

## 2.4.12

Source candidate; release verification, signed build and installed-client acceptance remain pending.

- Display the real supplier business number without exposing the internal UID in that cell; retain raw identities, mutation bindings, amounts and names.
- Keep standard supplier candidates ahead of automatically supplemented self matches only in flow recognition. Preserve suggestions and ambiguities, unrelated supplements and retained aliases; master-data imports retain their original stable-identity index.
- Keep a suggestion produced by that preference pending instead of assigning its candidate UID to financial rollups. Retain candidate review information, the original payee, manual ownership and the total amount.
- Server rollout and real recognition changes require their own current-baseline integration and business preview. This source candidate does not merge suppliers or rewrite historical ownership.

## 2.4.11

Source candidate; release verification, signed build and installed-client acceptance remain pending.

- Prevent a deferred Project Info-to-Suppliers switch from retaining the project table under the supplier heading. Preserve pending edits, history guards and the verified per-scope cache; load the supplier table after the original guard resolves.
- Show a sanitized navigation setup error and keep its requested view identity consistent, including failures before normal view assignment, so old-view callbacks cannot repaint the wrong table.
- Synchronize the existing current-client release fixtures and candidate documentation with 2.4.11; retain the independently frozen server release and historical upgrade examples.

## 2.4.10

Source candidate; signed build and installed-client acceptance remain unverified.

- Add the original Project Info import entry for reviewing API project names, with complete previous/standard names, explicit existing/new decisions, and inactive historical entries shown without confirmation controls.
- Preserve the original preview, confirmation, cancellation and background computation lifecycle. Follow verified effective project identities while retaining an open edit and account boundaries.
- Parameterize the original local release build's current/previous versions; preserve historical defaults, exact baseline hashes, signing and quality-gate checks. Signed installation and real-client acceptance remain separate steps.
- Match the original server's Project Info contract: display the business project number without substituting an internal identity, and accept an empty business number. Update the existing footer when the current cloud view is verified, loading or unavailable, without claiming that all source data was refreshed or hiding source-refresh failures.
- Restore the original pending leaf-edit fence through cloud acknowledgement, while retaining queued non-leaf fields, independent revisions and failed-input retries.

## 2.4.8

- Preserve grid selection during unchanged permission renewal and bind contract deletion to the selected contract header and its current revision.
- Keep rejected edits retryable and show pending-request recovery explicitly. Reuse the original idempotency key when the user retries an uncertain edit.
- Keep the original mutation acknowledgement intact when publishing project-scoped SSE events, so first responses and idempotent replays agree.
- Renew verified active Lark sessions within the existing short expiry and treat incomplete directory proofs as temporary failures. Confirmed revocation remains enforced; long-offline device refresh is not included.
- Stage migration 089 for the missing runtime INSERT/UPDATE grants on cost-code overrides, restricted to local-organization RLS policies. Production execution and signed distribution remain separately verified release steps.

## 2.4.7

- Add feature-gated international Lark company-account sign-in to the original login window. Keep the existing password and update entries, layout, colors, fonts and green/black animated panel.
- Open Lark authorization in the system browser and admit the desktop session only after server verification. Existing identity, permission, account-binding and session-revocation rules remain in force; the client does not assign roles.
- This is a product-source candidate. Signed build, isolated installation and 2.4.6-to-2.4.7 upgrade acceptance remain separate release steps. No editing-performance or visual-redesign changes are included.

## 2.4.6

- Commit an open cell editor through the existing save path before changing view or project scope. Clicking navigation no longer discards typed project type, cost owner or progress values; Escape still cancels without writing.
- Add real keyboard and navigation regressions covering PostgreSQL persistence, view revisit and independent-client convergence. This closes a gap in 2.4.5's model-level editing checks.

## 2.4.5

- Show server-verified new, updated, unchanged, reactivated, removed and conflicted source records before Lark import confirmation. Preview is read-only, shares the commit reconciliation rules and binds confirmation to the verified differences. Missing counts are shown as unknown, never as zero, including Ramp previews.
- Fix Cost Summary profile edits (project type, cost owner, progress and area type) using the profile's own revision instead of the financial publication revision; reject mismatched display content before issuing an editable snapshot.
- Respect runtime invalidation when returning to a cached view. Reuse current cached views locally and clear only their obsolete last-known read-only marker.
- Treat explicit HTTP revision conflicts as rejected edits, so they do not remain in the uncertain-operation slot and block subsequent editing.

## 2.4.4

- Preserve real source deltas larger than 8 MiB using negotiated, bounded lossless transport; retain one atomic commit and all permission, version, hash and idempotency checks.
- Compare stored source content when fingerprints are missing or stale, rather than requesting every unchanged row. No read backfills or rewrites the source.
- Qualify both Lark sources and both Ramp forms through related focused checks. The wire limit remains 8 MiB; decompression is authorized first and bounded to 128 MiB. No infrastructure expansion or migration.

## 2.4.3

- Fix source-update HTTP 413 at the public Nginx ingress: only source inventory and delta routes receive the existing client/API 8 MiB limit; ordinary routes retain their limits.
- Verify actual-size and chunked requests through real Nginx, oversize rejection, and the existing 40,000-identity/200-changed-row API boundary. No business-data, migration, API-image or capacity change.
- Patch qualification uses the explicitly approved focused Gate; signed update baseline is immutable 2.4.2.

## 2.4.2

- Prepare complete cached FLOW grouping on the existing snapshot worker before online validation; display the verified cache while cloud HTTP remains pending.
- Keep complete-cache local filtering and search available during freshness checks, while business editing stays read-only until authority is confirmed.
- Bind prepared display rows to scope, generation, language, columns and grouping settings; preserve canonical amounts, metadata and cache integrity.
- Desktop patch with focused Gate only. Retain server migration 086 and minimum client version 2.4.0; upgrade baseline is the immutable 2.4.1 package.

## 2.4.1

- Fix column-filter choices for complete local FLOW caches backed by shared display mappings; filtering, search and sorting consume the verified local data.
- Renew server-rejected access tokens once through the shared session refresh path without closing an otherwise valid session or discarding its verified FLOW cache. Explicit revocation and rejected refresh credentials still require authentication.
- Desktop-only patch over 2.4.0: retain the deployed server, migration 086 and minimum client version 2.4.0.
- Qualification: product-owner-authorized focused Gate only; no new full Gate pass. Historical full-Gate failures and remaining V2 performance/environment qualifications remain recorded.

## 2.4.0

Candidate preparation; not yet published. Further P1–P5 performance work and P6
project calculation controls are deferred; existing performance targets remain unmet.

- Keep complete FLOW loading and validated content/version binding, with incremental
  edits and source changes, raw source values, manual changes and project isolation.
- Add ledger reconciliation decisions and protected manual payment corrections,
  preserving accurate amounts, permissions, OCC and authoritative publication.
- Retain the completed metric/filter, interaction and visible recovery improvements.
- Keep ledger previews valid through unrelated foreign-project code edits while
  retaining local revision and matching-content validation.
- Preserve confirmed supplier-name identity when split recipients share a raw
  parent payee; ambiguous aliases and duplicate confirmed names still need review.
- Avoid repeated large-array scans while locking existing Lark parents, preserving
  source-version, protected-reference and cancellation/rollback checks.
- Detect Ramp form types from their actual headers at import. Reject ambiguous or
  invalid files and retain the server's scope and content validation.
- Treat a valid Lark Request No. as one parent process, select a complete source
  version by its timestamps, and report unresolved source/history conflicts.
- Prepare the 2.3.4-to-2.4.0 release path through migration 086, including transaction
  rollback, data-preservation and deployment-mode readbacks. Signing, production
  migration, real update/rollback qualification and publication remain separate.

See [V2 status and qualification boundaries](docs/COSTFLOW_DATA_PATH_REPAIR_V2_STATUS.md).

## 2.3.4

- Restore pure desktop attachment downloads through the original start button,
  saved directory and settings; separate the Tools and Download command bands.
- Keep combined filters and column filters intersected, with explicit checklist
  selection and scope-bound complete Flow snapshots and recoverable reads.
- Preserve leaf identities and raw source fields through edits, undo and reimport;
  retire proven superseded automatic identities, derive leaf membership after merging
  retained and automatic trees, and preserve empty groups after the last child
  is deleted while validating intentional zero-leaf results.
- Classify financial contributions before rollup, use explicit contract allocations,
  allow unknown allocation inputs as unclassified, and enable explicit manual incurred values.
- Recover temporary session failures without forced logout, retain true revocation,
  and cancel source collectors cooperatively when closing the application.
- Improve contract selection, budget diagnostics, selection sums, project navigation,
  frozen columns, filter positioning and shared visible project totals.
- Preserve ordered Payment item amounts/descriptions and verify reconstructed
  delta packages by trusted content identity while retaining safe full fallback.

See [the implementation and acceptance record](docs/BUGFIX_27_IMPLEMENTATION.md).

## 2.3.3

- Publish financial summaries before preparing project detail packets; prepare
  a packet only when requested under the explicit `deferred_v1` policy.
- Batch source writes and input-coverage reads, and avoid repeatedly scanning
  large import-job payloads while proving project readiness.
- Keep expensive preparation outside business write locks, retaining atomic
  validation of input revisions and publication authority before commit.
- Retain verified code/remark edit acknowledgments when an own SSE notification
  starts the pending read before the HTTP response arrives, allowing continued
  independent edits under the existing conflict checks.
- Avoid unrelated Ramp candidate locks for code/remark edits. Preserve amount,
  matching, ownership, raw-source, manual-edit and cross-client consistency rules.

Measurements, remaining publication wait and timing variability are recorded in
[CLOUD_PERFORMANCE_232.md](docs/CLOUD_PERFORMANCE_232.md). Calculation eligibility
and a local financial calculation engine are not introduced by this release.

## 2.3.2

- Share protected dropdown directories and terminal-job coverage within a
  multi-project publication, preserving each project's contract candidates.
- Retry safe cloud reads once after a transport failure; writes remain
  single-attempt when the server may already have committed them.
- Calculate signed-contract commitments within their registered project and
  Cost Code scopes using linked process and off-process costs, while retaining
  unassigned and unrecognized costs.

## 2.3.1

- Store compact authoritative project facts and shared job coverage, and assemble
  project views on the client. Project edits use dependency-scoped guards and
  bounded workers; ordinary reads no longer require project-view compute jobs.
- Reduce publication queries, serialization and GUI installation work. Preserve
  authoritative amounts, cross-client revisions and conflict checks for batch
  Cost Code, contract and financial-ledger edits.
- Keep verified same-account cached views visible and read-only during temporary
  connection failures; preserve permission revocation and reject stale edits.
- Show Cost Code English descriptions and area totals in cost summary details;
  restore budget quantity/unit-price details and project contract choices.
- Keep raw workflow codes faithful to the source and show recognition warnings
  only on recognized codes. Open download controls directly from the top menu.
- Show the installed version and an update entry before login, including the
  required-update path. Older clients without that entry can use Full Setup.
- Close detached views without ending the shared session, and finish owned
  loading workers so closing and reopening does not leave an invisible instance.
- Apply migrations057/058 through the formal deployment transaction with tenant
  permission and reference readback; retain current-data recovery after public
  writes resume. Production capacity and installed-client acceptance are recorded
  in the release evidence, separately from local tests.

## 2.3.0

### Supplier and project workspace

- Unify workers with suppliers while retaining original records, rates and
  historical recognition through an audited, atomic migration.
- Add supplier scope Cost Code candidates, explicit import mapping, stronger
  name recognition and refresh-time supplementation of unmatched payees.
- Add opt-in project supplier recoding, including off-process costs, and exact
  visible-row Excel code paste as personal atomic history actions.
- Open full independent view windows with shared login and personal history.
- Add twelve-column project cost summary detail and export from the same
  published subject facts and project areas.
- Restore checked downloads after server or local refiltering while preserving
  account, revision, pagination and visible-scope guards.
- Stream legacy recognition retention in one database query while keeping the
  migration atomic and memory use bounded.
- Upgrade schema with a verified database clone and restore the database and
  previous services together if maintenance fails before public entry reopens.

### Cloud and desktop repairs

- Publish shared project views and compressed desktop snapshots once per changed
  generation; bound concurrent construction, caches and request bodies. Preserve
  commit-ordered notifications and independent user display preferences.
- Add ten-step personal cloud undo/redo with continuous cross-view history,
  exact guarded inverses and atomic batch editing.
- Add local financial ledger mapping/comparison and explicit atomic accounting,
  recipient-aware flow/Ramp matching, payment/refund handling, full/partial
  reimports, protected manual changes and exportable reconciliation annotations.
- Fix subject-level merged pending/overrun/surplus, net parent variance, readable
  contract assignments and consistent supplier/fee/payment facts.
- Keep flow links and selected downloads on the desktop; add visible-row checks,
  supplier folders and URL deduplication. Improve frozen-column geometry,
  scrollbar arrows, bounded import dialogs and bilingual summaries.
- Remove content-translation models and code plus desktop workbook Save/Backup;
  retain static UI languages, cloud AI and existing server recovery controls.
- Retire known old private model/runtime files after installed-client login,
  using a shipped hash manifest and Windows handle-bound deletion. Preserve
  unknown, modified, linked and busy files and show retry guidance.
- Show the three shared source refresh timestamps, including unchanged successes.

## 2.2.8

### Restore authoritative view loading

- Restore project-rollup rebuilding for legacy pending amounts with valid
  thousands separators, such as `4,691.63`, while preserving stored overrides
  and rejecting malformed or non-finite values.
- Allow the first Workflow snapshot to display split leaves without requiring
  their hidden source parents as visible rows; retain source parent identities
  for split editing.
- Verify compound source Cost Codes against PostgreSQL's complete display
  value without appending the joined description list a second time.
- Publish new 2.2.8 assets through the retained signed-build and feed-last
  release path, using immutable 2.2.6 packages as the update and rollback baseline.
- Run the deployment upgrade with Docker Compose 2.27-compatible options;
  clear inherited source builds, forbid image pulls, and validate the merged
  immutable-image policy before stopping the running API.
- Verify the bundled root CA against the actual code-signing certificate chain
  before building or packaging. Reject unrelated CAs even when the build machine
  already trusts the signer; retain the normal signed-file verification.
- Keep the accepted 2.2.6 update baseline after the 2.2.7 candidate was withdrawn
  because its bundled CA did not match the signer. Preserve all 2.2.7 assets and
  failed acceptance evidence without overwriting them.

## 2.2.6

### Authoritative data lineage

- Build every project Workflow view from the complete organization Total Flow
  authority, preserve imported Speed Lark, Payment Lark and Ramp source fields,
  and publish downstream Cost Code and summary views from the same canonical
  leaf identities instead of recognizing or calculating the flow again.
- Keep unmatched rows visible for correction, keep rejected, recalled and Soft
  Cost rows in Workflow, and treat their dynamic-cost exclusion as an editable
  default rather than deleting the source fact.
- Standardize visible Cost Codes as numeric code plus English description,
  resolve recognition dropdowns from their authoritative project, supplier,
  worker and Cost Code sources without prepending internal identifiers, and
  restore the complete-parent-row editor for every split leaf.

### Cloud editing and financial hierarchy

- Apply allowed cell edits through asynchronous cloud mutations without a
  white-screen refresh, retain visible pending/failure/conflict state, and
  converge accepted values across Total Flow, project Workflow and downstream
  views. Administrators may override a flow total without rewriting existing
  manual split amounts.
- Derive filtered group and footer totals from unique authoritative facts so
  parent, child, flow and split display rows are never double-counted; keep the
  organization summary independent of a user's active filter.
- Preserve manual unincurred-cost overrides at level 1, 2 and 3, roll up only
  through levels that remain automatic, treat clearing an edited value as an
  explicit zero rendered blank, and flag a manually fixed parent when its
  visible child total no longer agrees. Dynamic cost remains incurred plus
  unincurred; excess and savings remain level-1 results.

### Import and release integrity

- Persist the complete successful source-import response with the idempotency
  record, so a late Ramp or non-Ramp retry returns the original immutable
  receipt even after mutable job or source metadata changes. Historical rows
  without a snapshot retain their compatibility fallback; malformed or unknown
  snapshot versions fail closed.
- Publish 2.2.6 only as a new exact-commit asset set through the retained Gate,
  certificate-store-signed local Build and independent release tail. The public
  v2.2.5 tag, versioned assets and captured feed/release evidence are immutable
  and must not be overwritten, relabelled or reused as proof for 2.2.6; the live
  feed pointer advances only after every new asset passes remote readback.

## 2.2.5

### Reliability and administration

- Preserve each desktop client's real network identity through the trusted
  production proxy path so one user's failed sign-ins cannot lock out every
  client behind the proxy.
- Close the Windows client without blocking the interface, safely finish active
  workers, release the single-instance lock, and allow the application to open
  normally after a forced or interrupted shutdown.
- Keep administrator password resets behind the existing server-enforced AAL2
  policy and guide the administrator through a TOTP step-up instead of weakening
  the Admin API or modifying another user's credentials silently.

### Deployment safety

- Preserve the trusted-proxy configuration in every maintained Business API
  deploy and rollback path, with readback that binds the live Kong identity and
  effective server configuration.
- Publish 2.2.5 as new immutable assets. The public 2.2.4 tag, packages, update
  feed entries, and historical evidence remain unchanged.

## 2.2.4

### Product recovery closeout

- Close every active-project/read-model authority gap behind the fourteen-view
  presentation contract, including independently proven empty scopes, complete
  field coverage, authoritative footer totals, cache invalidation, and
  projection completion.
- Complete explicit-key Chinese/English system UI while preserving company
  descriptions, project names, imported cells, and other business values
  byte-for-byte. Released 2.2.3 clients retain their compatible display wire.
- Complete server-enforced AAL2 password changes, peer-session revocation,
  remembered-password cleanup, audited mutations, and independent-client SSE
  convergence without changing real administrator credentials.
- Make Speed and Payment persistent-profile acquisition automatic through
  download, upload, parse, exactly-once confirmation, projection, and database
  readback. Speed exports select all data tables and reject duplicate or
  unrecognized sheets instead of silently losing data.
- Keep Speed's streaming parser byte-for-byte aligned with the frozen three-sheet
  transformer when attachment counts exist without hyperlinks, including the
  primary/fallback column rule and zero-valued detail normalization.
- Keep every project Workflow row visible, including rows whose effective
  "Include in Dynamic Cost" value is No. Rejected/Recalled rows remain a fixed
  financial exclusion, while raw user overrides stay editable and SSE updates
  no longer force an unnecessary full view download.
- Defer dropdown search focus until Qt has installed the cell editor, preventing
  recursive editor creation and the resulting Windows stack-overflow crash.
- Keep the Metrics view on its established organization-wide scope in both local
  and cloud navigation; scoped navigation may supply display context but cannot
  silently change the Metrics data contract.
- Keep Ramp website acquisition explicitly deferred while its external login is
  unavailable; signed-client Construction/Other manual imports remain required
  and are not described as website-capture success.

### Release safety

- Require the real-PostgreSQL lane in the retained candidate Gate and execute
  all production server entrypoints in a production-equivalent shadow before
  deployment. Any owner-stopped final Gate remains explicitly not GREEN.
- Publish 2.2.4 as immutable new assets; do not replace the public 2.2.3 tag,
  feed payloads, release, or historical evidence.
- Reject update-feed assets unless each entry is an object with a flat safe
  nupkg basename, a semantic version, a positive JSON integer size, and a
  complete SHA-256. The desktop downloads only the already validated asset and
  never lets a second tool reinterpret an untrusted feed path or output name.

## 2.2.3

### Product recovery

- Make all fourteen cloud views publish an explicit authoritative state instead
  of presenting building, incomplete, failed, stale, or unverified data as an
  empty success page. Fields, aliases, footer aggregates, widgets, cache
  invalidation, and exports now share the same presentation contract.
- Complete Chinese and English system UI coverage while preserving company
  dictionary descriptions and imported business values byte-for-byte. Internal
  revision/hash identities remain available to diagnostics but are hidden from
  normal status text.
- Route password changes through the Business API with current-password and
  server-enforced AAL2 verification, revoke other sessions, and clear the old
  remembered DPAPI password after success. Add audited operator-only recovery
  without a public reset backdoor.
- Close authoritative edit, delete/restore, clipboard/link, import preview,
  cancel, exactly-once, progress, projection, SSE, and independent-client
  terminals. Website acquisition keeps its browser profile and credentials on
  the desktop and visibly distinguishes manual upload fallback.

### Release safety

- Replace the retired 2.2.2 formal/41-action release control with the retained
  product Gate and one componentized release manifest. Production-equivalent
  PostgreSQL entrypoints and rollback are rehearsed before release.
- Sign 2.2.3 only through a Windows certificate-store thumbprint; PFX passwords
  are not accepted by the 2.2.3 release path.
- The accepted full-projection performance debt remains 31.6s/61.2s. Ordinary
  edits use incremental projection and must not trigger that full rebuild.

## 2.2.2

This entry describes the frozen release scope. Release completion is determined
only by the immutable terminal manifest, not by this tracked file.

### Features

- Move shared business reads, writes, projections, jobs, and collaboration to
  the PostgreSQL-authoritative cloud runtime with verified-cache presentation.
- Use `api.costflowx.com` with public hostname-verified TLS for production
  desktop traffic.

### Fixes

- Close the login/session ordering gap, empty cost-summary projection, frozen
  dependency packaging, taskbar discoverability, second-launch activation,
  Unicode close-confirmation, import identity, export-link, and cross-view
  consistency defects included in the 2.2.2 release plan.

### Business semantics

- Preserve the approved CostFlow financial, recognition, split, import,
  deletion/recovery, revision, and idempotency rules through executable
  semantic and product-behavior parity gates.

### Schema / migration

- Apply only committed, incremental Business API migrations; the prepared and
  terminal release manifests record the exact highest migration filename and
  version from the frozen source tree.

### Known issues

- Release status remains pending until the final exact-H staging, quality,
  signed-GUI, production, promotion, and post-promote evidence is terminal
  green. Any unresolved release blocker keeps the prepared manifest unready.

### Compatibility / rollback

- 2.2.2 fails closed instead of restoring local shared-business writes or stale
  fallback data. Rollback restores the previously bound service/database/feed
  state; data migrations remain incremental and source/artifact identities are
  retained in immutable prepared and terminal manifests.

> 创建人：汤怀鑫
>
> 下列 V0–V26 是早期本地数据库 schema 的历史，不是软件发布版本身份。
> 从 2.2.2 起，正式软件版本以本文件的 SemVer 条目、annotated tag 和不可变发布清单为准。

| 版本 | 主要内容 |
|---|---|
| **V0** | 建立本地数据库、数据录入与撤销／重做机制 |
| **V1** | 项目识别、三级拆分，以及合同与预算的基础结构 |
| **V2** | 支持多个数据来源并行管理，缓存按来源隔离 |
| **V3** | 合同金额支持先规划、后执行，二者独立记录 |
| **V4** | 预算细化至行级（序号与说明） |
| **V5** | 各数据来源独立记录刷新时间，增量更新互不覆盖 |
| **V6** | 每次修改记录原值、新值与操作人，全程可追溯 |
| **V7** | 一份合同可拆分至多个成本科目 |
| **V8** | 接入线上系统的已发生、待发生与动态成本，用于对账 |
| **V9** | 合同拆分支持审计备注 |
| **V10** | 合同区分规划与执行编号，支持招标与执行阶段对照 |
| **V11** | 统一汇入多个线上系统的交易流水，覆盖全维度字段 |
| **V12** | 建立云端数据镜像与智能识别字段，支撑多人协作与权限隔离 |
| **V13** | 工人名单支持版本化管理 |
| **V14** | 为关键数据表建立索引，提升大数据量查询响应 |
| **V15** | 按行级判断缓存有效性，仅重算发生变化的数据 |
| **V16** | 补齐历史数据的稳定映射 |
| **V17** | 成本科目释义支持软件内编辑；项目预算支持多版本管理 |
| **V18** | 支持人工指定支出归属合同，覆盖自动判定 |
| **V19** | 合同、项目、科目三层分解；引入中英文同义检索 |
| **V20** | 完善项目面积、类型与楼层等属性；新增合同投标状态 |
| **V21** | 支持时点成本汇总，用于时序对比与后评估 |
| **V22** | 区分汇总行下明细是否计入科目预算 |
| **V23** | 按项目归档的修改记录，以及误删数据的恢复 |
| **V24** | 引入账户登录、在线会话与角色化细粒度权限 |
| **V25** | 离线文档识别、成本科目语义匹配与本地核对，数据不出网 |
| **V26** | 修改记录跨设备汇总，采用追加式同步，云端保留近三个月 |
