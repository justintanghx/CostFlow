# CostFlow 2.2.2 最终全量上云主计划（唯一基线，Phase 0–9）

## 文档治理

本计划完整替代此前版本，并永久保留 Phase 0–9 骨架。后续修订只能：

1. 指明受影响的 `Phase N`；
2. 在决策台账增加“保留、修订或拒绝”及理由；
3. 修改对应阶段的具体条目；
4. 不得压缩成新的摘要计划，不得丢失停止条件、证据合同或发布链；
5. 不得读取旧任务重新构建历史，不得搜索 superseded H/runs；
6. 已由本计划、后续明确批准或本计划指定的 exact 2.1.27/2.2.0 证据唯一决定的事项，不得因实现、测试或叙述文档漂移重新询问；这些冲突必须作为实现偏差修复。只有上述权威均不能唯一决定、且会改变业务身份、金额、覆盖、权限、退休或生产发布行为的新事实，才允许一次性汇总询问；
7. 本轮 Plan 面板中用户批准的完整计划是语义权威；后续执行模式不得重新规划、压缩、改写或以旧文件覆盖本计划。

计划状态：

- Phase 0 已完成，不得重跑；
- Phase 1 已完成，不得重新裁决；
- 当前状态：`Phase 2A — READINESS FOUNDATION PENDING`；
- 不得直接进入 Phase 2 业务实现；
- Phase 2 必须严格按 `2A → 2B → 2C → 2D → 2E → 2F → 2G` 状态机推进；
- 完成首次计划镜像和 execution checkpoint 建立后，动态 HEAD、tree、worktree、阶段和唯一允许下一步只以 checkpoint 为权威；
- 当前 dirty Gate 仅为稳定性诊断，不是正式发布证据。

## 固定执行边界

- 唯一 worktree：`C:\tmp\CostFlow-parity-53377312`
- 下列 Git 身份仅为 **Phase 0 初始 handoff 历史身份**，不得继续解释为当前 HEAD/tree：
  - Phase 0 初始 HEAD：`dbfb03e875f38b5d9d9e514a8f41f212db2d3ec0`
  - Phase 0 初始 tree：`f94359b49a50edb543d3138a7011c5338751765c`
  - Phase 0 初始状态：detached、dirty，且仅有：

    - `scripts/phase9_semantic_parity_cloud_adapter.py`
    - `tests/test_semantic_parity_actual_producers.py`

- 当前动态 HEAD、tree、worktree、状态机阶段和唯一允许下一步不得硬编码在计划正文中；只以绑定的 execution checkpoint 为权威。
- Phase 0 初始 diff：2 files，162 insertions，13 deletions
- `git diff --no-ext-diff` 原始 12,080 字节 SHA-1：
  `f10924b06f009120c28316656a534737dd977902`
- 同一 diff 的 Git blob SHA-1：
  `408d6264a1abee765e53a8dc4a8d83b3c5d87973`

全程禁止：

- restore、stash、reset、clean、checkout 丢弃或覆盖当前 dirty diff；
- 修改 frozen `costflow/integrations/legacy_lark_ramp_transformer.py`；
- 在 Phase 9 前访问或写入生产；
- 在腾讯云真实库创建 namespace、fixture、job 或清理数据；
- 用 SQLite、fallback、SyncEngine、sync_queue 恢复共享业务权威；
- 修改 Oracle、Golden 或财务公式来取得 GREEN；
- 把 dirty Gate、focused staging 或 pre-sign evidence 冒充正式发布证据。

所有 mutation、job、fixture、性能、恢复演练只在本机一次性 Docker PostgreSQL
执行。腾讯云在 Phase 9 前只允许在已有绑定机械失败且获得批准后进行只读 raw
source 导出。

## 已确认决策台账

| 领域 | 最终规则 |
|---|---|
| 三类识别 | 项目名称/地址、供应商名称、成本代码的标准化、模糊匹配、阈值、方法和状态全部以 2.1.27 为准 |
| 识别版本 | commit `08a6e0c0662752ee8797a8a0af288ae02d3932a2`，tree `4edf410f21026441a88e772648a331e3187629db` |
| 其他计算 | 继续以正式 2.2.0 成熟桌面 P1 为基础 |
| 2.2.0 版本 | tag `v2.2.0-phase9` → commit `265c93fef12035a72bce302b5893c74e7985a879`，tree `bf7be04e6233a6638cdacbd2206dafef0a1e9759` |
| 2.2.0 财务路径 | 使用成熟桌面 P1 单一口径，不采用同 commit 中迁移期“已发生=已付款”的云读模型 |
| 2.2.1 二进制资产参考 | `release_2_2_1_binary_asset_reference` 只证明公开 2.2.1 资产的版本、bytes 和 SHA-256；不得据此推断 34 项源码 delta 实际包含于发布字节 |
| 2.2.1 provisional delta manifest | `release_2_2_1_provisional_delta_manifest` 绑定 34 项用户批准的防回归保护/调查清单；commit `f353dc1c0ccbcafdee6474a3076eca16656ee497`、tree `9da186cc3aee70bcd99009c443979b4a3949f202` 仅为 provisional source ceiling，`source_identity_status=UNBOUND`，不得称为正式 source identity、exact release H、Oracle 或 binary observation |
| 后续批准 | 有可追溯证据的 approved 2.2.2 和 current cloud architecture 继续优先于旧版本默认值 |
| 名称与编号 | 名称/地址是业务权威；项目号、供应商号只展示；内部继续使用稳定 UUID |
| 剩余未付款 | `max(动态成本 - 已付款, 0)` |
| 功能清单 | 2.2.0 基础行为加 2.2.1 有限保护 manifest 中按逐项 `protection_basis` 确认应保护的功能、修复和架构变化为保护底线，并保留有证据的后续新增；二进制资产本身不自动证明源码 delta，未批准缺失一律 RED |
| 旧外部动态成本 | 隐藏且未接线的 `scope.dynamic_cost` 外部快照正式退休；动态成本由 PostgreSQL 权威事实计算 |
| 旧网页快捷方式 | Bid Table 等六个未接线快捷方式退休；保留真实行级、合同预览和下载 Link |
| 导入格式说明 | 恢复并更新为当前云端导入合同 |
| Vendor/Contract Scope | 分别并入供应商主数据和合同台账/成本代码流程，不恢复独立导入类型 |
| Ramp 上传 | 用户始终上传完整 form；云端负责识别既有、新增、修改和退休 |
| Ramp 集合 | 两个 form 是同一个 Ramp 业务集合；form 只用于表头 adapter、provenance 和退休范围 |
| Ramp 父身份 | `Receipts Link` 是必需的付款父身份；不同 Link 永不自动匹配 |
| Transaction Link | 可选；存在时必须与同一行的 `Receipts Link` 完全一致 |
| Ramp 行身份 | Link 父身份下使用九项稳定 fingerprint 与持久 occurrence；金额不进入 fingerprint |
| Ramp 重复 | 文件内完全相同的多行全部保留；完整文件重传时按 multiset 一一匹配，不重复新增 |
| Ramp 三类 hash | raw 审计 hash、canonical 内容 hash、稳定 fingerprint 分离 |
| Ramp 歧义 | 阻止确认，要求用户明确配对、作为新行或取消；不覆盖人工内容 |
| 人工金额 | 仅在严格唯一、仅金额变化、守恒等条件满足并经 preview 确认后比例重算 |
| form 退休范围 | 上传一个完整 form，只退休此前来自同一 form 且本次缺失的行 |
| 云端权威 | PostgreSQL 是唯一共享业务权威；共享业务本地读写、fallback、queue、SyncEngine 为零 |
| 8443 | 执行“关闭→验证→重开→验证→再次关闭→最终验证”，发布结束时保持关闭 |
| GitHub Release | annotated tag 后创建并回读正式 GitHub Release，作为 terminal 硬门 |
| 恢复门 | 发版前完成应用级恢复；完整 Supabase 平台裸机 DR 发版后独立完成 |
| 质量与构建 | 性能 GREEN 后才冻结 release-final H；随后唯一完整门、唯一无缓存签名构建 |
| H 与构建 | 正常成功路径只在 Phase 3 创建一个 clean exact H；`clean parity candidate`、`parity candidate`、`release-final` 均为同一 commit 的验收状态，不创建中间 commit、source archive 或安装包；真实 RED 必须先 fan-in 全部仍可安全收集的根因，再形成一个替代 H |
| 真实 RED | 先收齐共同根因；代码变化产生新 H 后，旧 H 的正式证据全部失效 |
| Semantic inventory 数量纠错 | record fields 以权威常量和 matrix 的14项为完整全集；leaf fields 以权威常量和 evidence 合同的20项为完整全集；原15/21为无对应ID的计划计数错误，不新增业务字段 |
| Recovery execution 勘误 | `D221-019`、`D221-021` 的唯一 `protection_basis=CONFLICTS_WITH_CONFIRMED_ORACLE`；conflict 集仍为4项，pure superseded 集由7项纠正为5项；此项仅消除 superseded/conflict 数量交叠，不改变 superseded 历史、2.2.0 P1 财务 Oracle、权限、金额、人工保护范围或 retirement；Phase 4–7 历史失败终局分类为 `EXECUTION_METHOD_FAILED` 及其派生 Gate blocked，新增业务 RED 数量为0；当前 `REAL_PATH_SIMPLIFICATION` diff 是唯一且已经消费的 recovery implementation batch；下一合法动作是唯一 Phase 2G full diagnostic recheck；replacement H 和 source archive 各剩1次 |
| Phase 7S stabilization | Phase 7、Phase 7R 和旧 exact-H campaign 已关闭；当前唯一授权是质量门与验收工具稳定化。证据改用 P/T 双身份，tool-only 修复不得改变 P；本阶段不运行 root05、正式性能、release H/source archive、Phase 8/9 或生产动作。 |

## 公共接口、数据模型与证据合同

### Ramp 导入接口

继续使用现有 `/imports/files`，不新增平行导入框架。`source_ramp` 增加：

```text
form_key = other_ramp | construction_ramp
snapshot_mode = complete_form
identity_version = ramp.identity.v2
base_revision
idempotency_key
```

Ramp 不向用户提供 incremental/snapshot 选择；固定为 `complete_form`。其他导入类型
保持既有模式。

Preview 必须返回：

```text
file_sha256
form_key
input_row_count
exact_existing_count
new_count
amount_only_change_count
retire_count
reactivate_count
duplicate_multiset
ambiguous_matches
manual_overlay_impacts
raw_multiset_hash
canonical_multiset_hash
current_collection_revision
preview_token
confirm_allowed
```

Confirm 必须重新验证 preview token、base revision、文件 hash 和当前 collection
revision。存在未解决歧义时 `confirm_allowed=false`。

### Ramp 数据身份

```text
transaction_parent_hash =
  SHA-256(trim(Receipts Link))

canonical_fingerprint =
  SHA-256({
    transaction_date,
    project,
    merchant_name,
    user,
    card_last_4,
    memo,
    category,
    cost_code_id,
    cost_code
  })

record_key =
  ramp:txn:<transaction_parent_hash>
  :line:<canonical_fingerprint>
  :occ:<persistent_ordinal>
```

规则：

- 不提取 Link 内所谓 UUID；
- 不把完整 URL 明文放入 record key；
- 不把金额、External ID、收据状态、记账/清算日期、文件名、行号或未知列放入 fingerprint；
- occurrence 在两个 form 的统一 Ramp scope 中持久分配；
- 已存在 occurrence 永不重排、复用或重新编号；
- 初始正式 snapshot 按 `other_ramp → construction_ramp` 顺序建立；
- 后续普通上传按持久状态协调；
- 并发上传由 `source_rows:ramp` collection revision 锁串行化。

### 三类 hash

| 字段 | 精确内容 | 用途 |
|---|---|---|
| `raw_row_hash` | 原始表头顺序下完整表头—值，包括未知列 | 审计、完全相同重传 |
| `canonical_content_hash` | 带 schema version 的完整 canonical 业务内容，包括金额和业务可见字段 | revision、幂等、parity |
| `canonical_fingerprint` | 上述九项稳定字段 | 行匹配分组，不等同内容版本 |

### PostgreSQL migration

在 migration 041 后新增 additive/idempotent migration 042。`source_transactions`
增加：

- `source_form_key`
- `identity_version`
- `transaction_parent_hash`
- `canonical_fingerprint`
- `occurrence_ordinal`
- `raw_row_hash`
- `canonical_content_hash`
- `retirement_reason`

`source_import_batches` 增加：

- `source_form_key`
- `file_sha256`
- `raw_multiset_hash`
- `canonical_multiset_hash`
- `business_changed`
- `receipt_status`

增加 Ramp 身份唯一索引和 form-scope retirement 索引。不得物理删除 source row、
人工 overlay、split、revision、audit 或恢复历史。

### Oracle 与 PRODUCT 合同

逐规则/逐 operation 记录：

```text
oracle_profile
oracle_version
oracle_commit
oracle_tree
reason
approval_reference
override_order
```

正式 profile：

- `recognition_2_1_27`
- `calculation_2_2_0_p1`
- `approved_2_2_2_override`
- `current_cloud_architecture`

`reason` 是 Oracle 选择原因的证据审计枚举，只允许：

```text
RECOGNITION_BASELINE_2_1_27
CALCULATION_BASELINE_2_2_0_P1
APPROVED_2_2_2_OVERRIDE
CURRENT_CLOUD_ARCHITECTURE
```

它与源数据的 Reason for Payment、流程原因、备注等业务字段完全无关，且不得进入
源数据识别、行身份、fingerprint、content hash、金额计算或业务 revision。
`override_order` 只能由代码按已批准全局 Oracle 顺序过滤生成，仅包含该规则实际
经过的 base→override；调用者不得填写或覆盖。2.1.27/2.2.0 profile 必须逐规则
携带精确 version/commit/tree；非 Git profile 的三项必须显式为 `null`，不得省略，
但 evidence 顶层仍必须绑定 candidate H/tree。`approved_2_2_2_override` 每条规则
必须带具体 `approval_reference`，缺失即 fail-closed。

`current_cloud_architecture` 只能描述 API、PostgreSQL、revision、SSE、job 等传输和
权威架构，不能冒充 lifecycle、AI writeback 或视图业务 Oracle。

这些字段只补全 evidence 合同，不得新增或改变任何业务语义。

2.2.1 PRODUCT provenance 严格拆分为两个彼此独立、不可互相推导的合同。两者都不是
Oracle profile 或 reason；本次审计确认 `RELEASED_2_2_1_SEMANTIC_CHANGE=0`，因此
不得新增 2.2.1 Oracle reason/profile。

#### `release_2_2_1_binary_asset_reference`

该合同只证明公开 2.2.1 资产的版本、bytes 和 SHA-256：

| Public feed / asset | Bytes | SHA-256 |
|---|---:|---|
| `releases.win.json` | 251 | `FBD4A02BABD9E5E7DCCDFF6A0328E15C1683ED3ED665B67119019D874C2F9BF0` |
| `CostFlow-2.2.1-full.nupkg` | 173,251,001 | `23040D967ECB41CE7F9A041FCC66F1052436171C53E6DD738A578299A9C0BC28` |
| `CostFlow-win-Setup.exe` | 177,714,904 | `EB9DF9B28AFD8F00FD9A8E9AD243C2D467E36063841C7435DE70307C4E3F3D4E` |
| `CostFlow-win-Portable.zip` | 173,249,825 | `6BE7CE04D4E10C4379DDE648A5689AD986CC7E34C8E87FBB99ABAAE88C073D60` |

该合同不得自动证明 `release-2.2.1-delta-audit.json` 中任一源码 delta 实际包含于这些
发布字节；没有逐项二进制观察证据时，任何 delta 均不得标记为 `BINARY_OBSERVED`。

#### `release_2_2_1_provisional_delta_manifest`

该合同绑定：

| Evidence | Bytes | SHA-256 |
|---|---:|---|
| `release-2.2.1-delta-audit.json` | 187,656 | `EF7B873EA2EFA99F50F0357DA0E8B963FD317B713F959826F2D1CF3DE713133E` |

并显式记录：

```text
reference_id = release_2_2_1_provisional_delta_manifest
source_identity_status = UNBOUND
provisional_source_ceiling_commit = f353dc1c0ccbcafdee6474a3076eca16656ee497
provisional_source_ceiling_tree = 9da186cc3aee70bcd99009c443979b4a3949f202
```

34 项 delta 是用户批准的防回归保护/调查清单，不得冒充正式 source identity 或
binary observation。每项必须记录且只能记录一个 `protection_basis`：

```text
BINARY_OBSERVED
PROVISIONAL_SOURCE_PLUS_USER_APPROVAL
SUPERSEDED_BY_APPROVAL
CONFLICTS_WITH_CONFIRMED_ORACLE
UNRESOLVED
```

规则：

- `BINARY_OBSERVED` 必须带该 delta 的逐项二进制观察收据；只有资产级 bytes/SHA 不足以使用该值；
- `PROVISIONAL_SOURCE_PLUS_USER_APPROVAL` 表示基于 provisional source ceiling 加用户批准的防回归保护；
- `SUPERSEDED_BY_APPROVAL` 不得恢复；
- `CONFLICTS_WITH_CONFIRMED_ORACLE` 服从已确认 Oracle；
- `UNRESOLVED` 进入 collect-all DISCOVERY，不得自动修复；
- 18 项当前 `PRESENT_AND_REACHABLE` 功能继续是保护要求，但其依据必须逐项如实记录，
  不得仅因当前可达或存在发布资产而标记为 `BINARY_OBSERVED`。

provisional commit/tree 不能充当正式 2.2.1 source identity、exact release H、Oracle
或发布字节观察。将来若找到正式 source archive/build manifest/commit binding，只机械
升级 provenance，不得改变本计划已经确认的业务规则。

旧的“2.1.27 是唯一全局 Oracle、禁止 2.2.0”合同不得继续用于 2.2.2 terminal。

### 所有正式 evidence 的共同 binding

```text
release_version
commit
tree
source_archive_path
source_archive_sha256
migration_ledger_hash
canonical_snapshot_sha256
fixture_manifest_sha256
runtime_manifest_sha256
oracle_profile_hash
database_fingerprint
release_2_2_1_binary_asset_reference
release_2_2_1_feed_sha256
release_2_2_1_asset_hashes
release_2_2_1_provisional_delta_manifest_sha256
release_2_2_1_source_identity_status
provisional_source_ceiling_commit
provisional_source_ceiling_tree
canonical_plan_sha256
```

每个正式 evidence 必须直接携带并交叉验证这些字段，不允许 wrapper 补贴或人工重贴。
`canonical_plan_sha256` 存入 execution checkpoint/evidence，并按计划文件镜像后的最终
原始字节计算；不得在计划正文内自引用。

### Execution checkpoint 合同

execution checkpoint 是独立于计划正文的动态控制收据；计划自身不得嵌入当前计划
SHA、修改前后 bytes/SHA、diff artifact、动态 inventory hash、worktree 运行状态或
当前预算剩余值。

每次上下文恢复和每次状态迁移前，必须完整读取并机械核对：

1. 当前 worktree 的 `AGENTS.md`；
2. 本轮用户批准的完整可见 Phase 0–9 计划及其文件镜像；
3. `release_2_2_1_provisional_delta_manifest`；
4. 绑定的 execution checkpoint。

checkpoint 必须至少记录：

```text
visible_plan_identity
plan_file_path
plan_file_bytes
plan_file_sha256
current_state_machine_state
head
tree
worktree_status
semantic_inventory_hashes
product_inventory_hashes
full_cloud_registry_hashes
authority_manifest_hash
restore_inventory_hash
performance_inventory_hash
release_readiness_inventory_hash
authority_source_provenance
database_provenance
only_allowed_next_action
replacement_h_budget_remaining
source_archive_budget_remaining
release_2_2_1_provisional_delta_manifest_path
release_2_2_1_provisional_delta_manifest_bytes
release_2_2_1_provisional_delta_manifest_sha256
```

当前 HEAD/tree、状态机阶段、动态 inventory hashes、数据库 provenance、唯一允许下一步
和剩余预算只存在于 checkpoint。任一计划身份、文件 hash、状态迁移、manifest 或
worktree 状态不一致，立即停止；不得依赖聊天记忆自行补全、猜测或越过状态机。

### 可见计划与计划文件镜像合同

本轮 Plan 面板中用户批准的完整计划是语义权威。切换到执行模式后，第一项且唯一允许的
初始动作是：

1. 完整读取当前 worktree 的 `AGENTS.md`；
2. 将本轮批准的可见计划原样镜像到  
   `docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`；
3. 不得重新规划、摘要、格式化、改写或混入聊天记忆；
4. 计算镜像文件的 bytes 和 SHA-256；
5. 建立 execution checkpoint，并把当前状态记录为  
   `Phase 2A — READINESS FOUNDATION PENDING`；
6. 机械证明可见计划与文件镜像语义及原始内容一致；
7. 只有镜像和 checkpoint 均成功后，才允许执行 checkpoint 给出的下一步。

若可见计划与文件镜像不一致，立即停止；不得进入 Phase 2A、修改产品代码、创建 H、
生成 archive 或运行任何 producer。

# Phase 0 — Handoff 与 standalone Gate（已完成，不得重跑）

## 已完成身份门

- Phase 0 初始 HEAD/tree/detached/dirty 文件集合与既定 handoff 一致；
- diff 原始 SHA 与 Git blob SHA 已分别记录；
- 未 restore、stash、commit、reset、clean 或修改 Phase 0 初始 dirty diff。

## 已完成 Gate

| 文件 | 字节数 | SHA-256 |
|---|---:|---|
| `scenario.json` | 4,288,409 | `79AB1EF7E078FA2F89C5CDCB9865675FEA6B5FF89969AED9F42E7F1F19978C76` |
| `legacy.json` | 209,929,327 | `5AC18D2AE7B36D3B1F957AC52555E5793C1BB50E2793BD8AD95D8D3A49668AF0` |
| `cloud-standalone-stabilization.json` | 557,737,556 | `BEE26E630F4B6C80BED2CDA7BD29962A0A79FF1E9D7FAF2F99D56B9B7951F47D` |

Gate artifact：

- 路径：`C:\tmp\CostFlow-parity-dbfb03e-gate-standalone-20260719-01`
- 字节数：47,745,530
- SHA-256：`2D43EF48F2647171B70B2965DF4EF8F215B7E7CDC0024D56641A41135E073341`
- technical completion：PASS
- semantic：RED

完整主要差异：

- missing leaves：0
- extra leaves：0
- duplicates：0
- amount-conservation failures：0
- active leaf differences：3,285

  - project recognition/value：3,216，涉及 1,093 个唯一 key
  - cost-code：49
  - vendor attribution：16
  - contract attribution：3
  - rounding：1

- 14 个视图全部读取；13 个有差异，`project_budget` 无差异；
- 下游 view diffs：10,748；
- 三项 manual-override 差异已归 `KNOWN_BUG_FIXED`；
- standalone cloud evidence 的四项 `postgres_binding` 未覆盖。

该 Gate 使用过宽的 2.1.27 全局参考，只证明 compare 工具完整读完 evidence。
不得称为 BUSINESS terminal、exact-H PASS、final H 或发布证据。

Phase 0 完成时的唯一下一步为 Phase 1 根因重裁决；Phase 1 现已完成。不得重跑当前
producer 或 standalone Gate。

# Phase 1 — 完整根因 fan-in 与组合 Oracle 裁决

## 目标

将 Phase 0 全部差异按正确版本基线一次性归并，不逐叶修补。

## 组合 Oracle

### 2.1.27 负责

- 项目名称及地址标准化；
- 项目模糊匹配、阈值、状态和方法；
- 供应商名称标准化、模糊匹配、阈值、状态和方法；
- 自动成本代码识别；
- 自动识别与用户确认状态的优先级。

识别结果写入 2.2.x 稳定内部 UUID；不得重新以项目号、供应商号为业务身份。

### 2.2.0 成熟 P1 负责

- source parsing 后的业务标准化；
- split、叶行、金额分摊和舍入；
- 合同拆分、合同归属及付款归属；
- 人工修改优先级；
- 删除、恢复和业务生命周期；
- AI 结果写回；
- 14 视图非识别业务字段；
- 财务事实：

  - 有合同成本码：`max(合同承诺额, 该合同归属付款净额)`；
  - 无合同成本码：付款净额，包括退款；
  - 待发生：每个成本代码先算 `max(预算 - 已发生, 0)` 再汇总；
  - 项目级人工待发生 override 最后优先；
  - 动态成本：`已发生 + 待发生`；
  - 超支/结余按同一层级口径；
  - 剩余未付款采用后续批准的 `max(动态成本 - 已付款, 0)`。

### 后续批准优先

- 名称/地址权威和隐藏 UUID；
- Ramp 完整 form、Link 父身份、multiset 和人工保护；
- PostgreSQL 唯一共享业务权威；
- revision、幂等、audit、SSE、job 和验证缓存；
- “不计入动态成本”的主行及付款子记录可查询，但不得进入任何财务汇总；
- 有独立不变量证明的历史 bug 修复。

### 2.2.1 release/product 有限保护 manifest

`release_2_2_1_provisional_delta_manifest` 的 34 项 delta 全部进入有限 manifest，并
使用固定 bytes/SHA-256 绑定。该 manifest 是用户批准的防回归保护/调查清单，不是
正式 source identity 或 binary observation，也不新增 BUSINESS Oracle。每项必须带
逐项 `protection_basis`：

- 18 项 `PRESENT_AND_REACHABLE` 继续是当前 2.2.2 必须保留的 PRODUCT 保护项；
  没有逐项二进制观察收据时使用 `PROVISIONAL_SOURCE_PLUS_USER_APPROVAL`，不得使用
  `BINARY_OBSERVED`；
- `PRESENT_BUT_UNREACHABLE`、`DRIFTED` 和 `UNRESOLVED` 进入 Phase 2D
  collect-all DISCOVERY，必须先完整收集调用链和行为证据，不得直接自动修复；
- 7 项 `SUPERSEDED_WITH_APPROVAL` 使用 `SUPERSEDED_BY_APPROVAL`，不得恢复；
- 4 项 `CONFLICTS_WITH_CONFIRMED_ORACLE` 使用同名 protection basis，分别服从
  exact 2.1.27 三类识别、exact 2.2.0 P1 计算和已批准 2.2.2 规则。

三项原 `AMBIGUOUS` 使用以下已批准裁决，不得重新询问或自行改向：

- `D221-023 payment analysis`：保留已发布用户功能入口和行为表面；全部计算结果使用
  当前已确认组合 Oracle，不得恢复受旧 rollup 污染的数值语义；
- `D221-027 dynamic snapshot`：归为 `SUPERSEDED_BY_APPROVED_2_2_2`；旧外部
  dynamic snapshot 继续退休，不得恢复；
- `D221-031 source binding`：公开发布字节只构成
  `release_2_2_1_binary_asset_reference`；34 项源码 delta 仍属于
  `release_2_2_1_provisional_delta_manifest`，源码边界保持 provisional/`UNBOUND`。
  两者不得互相推导；其技术 provenance 状态可在 DISCOVERY 中只读核对，但不再构成
  业务歧义或自动修复依据。

## 根因分类

每个批次且只能归入：

- `TOOL_OR_ADAPTER_BUG`
- `UNAPPROVED_SEMANTIC_DRIFT`
- `APPROVED_CHANGE`
- `KNOWN_BUG_FIXED`
- `OBSOLETE_LOCAL_ARCHITECTURE`
- `AMBIGUOUS`

每批记录数量、规则、Oracle profile、最多三个代表 parent/record key、修复方向、
受影响测试/terminal、批准或历史证据。

## PRODUCT 功能清单

从 2.2.0 tag 的代码、`DEVELOPMENT`、feature map、Qt entry code 和测试建立基础
reference-only inventory，并分别绑定 `release_2_2_1_binary_asset_reference` 与
`release_2_2_1_provisional_delta_manifest`。34 项 delta 按逐项 `protection_basis`
构成防回归保护/调查面，不得统一描述为发布字节已经证明：

- 排除 tests 中伪 Qt 控件；
- 稳定 action/control ID 为主身份；
- 文件路径、中文/英文文本和模块搬迁只作辅助；
- 不运行或修改旧客户端；
- operation/scenario 数量以净化后 manifest 为准，不硬编码 835。

必须保留 14 个 ViewMode 全操作、主数据/预算/合同/工人/付款/报告/无流程成本、
附件/右键/复制粘贴/翻译/AI/导入导出、登录/密码/用户/权限/MFA/Cloud Jobs/
诊断/中英文，以及下列有证据的 2.2.0 后新增：

- 权威源数据查看；
- revision 冲突弹窗；
- 无流程成本付款子记录；
- 权威行 Link 和合同 Link；
- 合并单元格复制；
- 服务器文件 preview/confirm；
- 14-view 原子 snapshot、验证缓存和 SSE。

明确退休本地冲突 inbox、dead queue、Local Rescue、本地恢复/对账、本地保存、
手动拉取、本地重算、SyncEngine/queue/fallback、`scope.dynamic_cost`、六个未接线
网页快捷方式、独立 Vendor/Contract Scope import type 和未接线 View Session Cache。

Phase 1 的裁决结果只定义后续有限 discovery 和保护边界；不得据此跳过 Phase 2A–2E
直接进入实现。

# Phase 2 — 强制 Foundation、Discovery、单一实现与完整复查

## 目标

在 Phase 2 内严格分离发现阶段与修复阶段，先冻结有限全集、完整收集所有可发现 RED、
统一 fan-in，再执行一个共同实现批次和一次完整诊断复查。

不得等到 terminal、性能或签名阶段再补已知 runner、database provenance、authority
binding、worker/job、preflight 或 collect-all 缺口。

## Phase 2 反过度工程合同

1. Phase 2A–2G 只是同一轮工作的控制状态，不是七个独立工程项目、提交、测试套件或证据体系。

2. `REUSE FIRST`：

   - 必须复用现有 runner、registry、manifest、测试文件和 evidence 入口；
   - Discovery 默认新正式 runner=0；
   - 新 framework=0；
   - 新测试文件=0；
   - 新问题跟踪系统=0；
   - 可以在现有文件中做最小必要修改。

3. 如果现有入口确实无法表达冻结合同，必须一次性返回：

   ```text
   DISCOVERY_SCOPE_EXPANSION_REQUIRED
   ```

   并说明唯一缺口、最小新增文件及理由。未经用户批准不得建设新框架。

4. collect-all 是顶层 orchestrator 的责任。底层 validator 可以单项失败，由顶层捕获、记录并继续；不要求每个低层 validator 分别建设 collect-all 机制或测试。

5. 双独立失败负测只按六个顶层 terminal 家族复用一个参数化合同：

   - Semantic；
   - PRODUCT；
   - FULL-CLOUD；
   - Restore；
   - Performance；
   - Release。

   不得为每个 rule、operation、table、collector 或 RED 创建独立测试文件。

6. Phase 2C–2G 中的 Performance readiness 和 Release readiness 只验证：

   - registry/ID 全集；
   - binding；
   - schema；
   - preflight；
   - mock/loopback；
   - evaluator collect-all 能力。

   不得提前运行 Phase 7 正式性能、Phase 8 完整门/构建或 Phase 9 生产路径。

7. 禁止测试笛卡尔积。Discovery 只访问冻结 ID 全集的最小必要场景；语言×网络×规模×权限×operation 的正式矩阵只在计划指定的正式阶段执行。

8. 同一共同根因无论影响多少 record/operation，只增加：

   - 一个参数化根因测试；
   - 一个必要的真实用户入口/端到端测试；
   - 必要不变量。

   禁止为每个 leaf、record key 或 delta 建立测试。

9. Artifact 预算：

   - 每个 surface 每个 pass 最多一个汇总 artifact；
   - 全部 surface 一个统一 fan-in artifact；
   - 一个统一 recheck 结果；
   - 不为每次尝试或每个 RED 创建正式 artifact。

10. 运行预算：

    - 每个 surface 一次 Discovery；
    - 修复后一次 Diagnostic Recheck；
    - 已成功 surface 不因另一 surface 失败而重跑；
    - 中断恢复只能从相同输入 hash 的 checkpoint 继续，不能重新执行已完成部分。

11. “全部可发现 RED”只指 Phase 2C 冻结的有限验收全集。禁止在 Discovery 中进行无边界 repo-wide bug hunt、泛化重构、未来需求设计或与 2.2.2 发布无关的清理。

## Phase 2 强制状态机

Phase 2 内部唯一合法顺序：

```text
Phase 2A READINESS FOUNDATION
→ Phase 2B FOUNDATION FREEZE
→ Phase 2C DISCOVERY UNIVERSE FREEZE
→ Phase 2D COLLECT-ALL DISCOVERY
→ Phase 2E ALL_DISCOVERABLE_RED_FANIN_COMPLETE
→ Phase 2F ONE IMPLEMENTATION BATCH
→ Phase 2G FULL DIAGNOSTIC RECHECK
→ Phase 3 ONE EXACT H
```

禁止：

- 跳步；
- 倒序；
- 边发现边修复；
- 发现一个 RED 立即修改；
- 单项修复后创建 H；
- 在 2G 前运行正式 producer；
- 未满足上一步硬门便进入下一步。

当前初始状态为 `Phase 2A — READINESS FOUNDATION PENDING`。执行模式建立
execution checkpoint 后，后续状态只由 checkpoint 机械迁移。

## Phase 2A — READINESS FOUNDATION

仅允许形成未提交的 diagnostic/preflight/existing-runner foundation 改动，用于：

1. clean database provenance；
2. complete authority binding；
3. collect-all readiness；
4. complete baseline restoration/readback；
5. 现有 semantic、PRODUCT、FULL-CLOUD、restore runner 的 diagnostic collect-all 能力。

不得：

- 修改业务语义；
- 修改 Oracle；
- 修改公式、识别、权限、身份、人工覆盖或退休规则；
- 修改 shipping 产品行为；
- 新建平行正式 runner/framework；
- commit、stage、创建 H 或 archive；
- 运行正式 producer、terminal、performance、build 或 release；
- 访问生产。

允许：

- 修改现有 diagnostic/preflight/runner foundation；
- 运行 focused/negative tests；
- 使用任务独占的本机 disposable PostgreSQL；
- 写入此前不存在的 repo 外诊断输出；
- 机械核对 authority source、database provenance、ports、sessions、tokens 和 DSN。

## Phase 2B — FOUNDATION FREEZE

2A 的 foundation focused/negative checks 全部 GREEN 后，必须冻结并写入 execution
checkpoint：

- foundation dirty diff 文件集合；
- numstat；
- diff hash；
- runner/preflight 版本；
- clean authority source provenance；
- clean disposable baseline database provenance；
- expected database/table manifest 来源；
- output、port、token/session 和 DSN 隔离合同；
- collect-all 负测结果。

进入 2B 后，foundation 内容冻结。2B 后 foundation 不得再变化；若发生变化，必须返回：

```text
FOUNDATION_FREEZE_INVALIDATED
```

并立即停止。不得自动重跑 2A→2B，也不得消耗第二轮预算。

## Phase 2C — DISCOVERY UNIVERSE FREEZE

DISCOVERY 开始前，必须从代码、migration、shipping registry、manifest 和既有合同
机械生成完整 ID 集合、精确 count 和 SHA-256。不得只报告数量、minimum 集合或人工
摘要。

### Semantic 有限全集

必须分别冻结：

| Inventory | 固定数量 |
|---|---:|
| Semantic rule IDs | 22 |
| Semantic operation IDs | 10 |
| Semantic view IDs | 14 |
| Semantic record field IDs | 14 |
| Semantic leaf field IDs | 20 |
| Semantic difference/invariant category IDs | 6 |

每个 inventory 必须记录：

```text
inventory_id
source
expected_ids
count
sha256
```

### PRODUCT 有限全集

必须机械冻结：

- 全部 operation IDs；
- 全部 scenario IDs；
- 每项来源；
- 精确 count；
- ID 集合 SHA-256。

禁止硬编码 `835`。最终数量只能来自净化后的真实 manifest。

### FULL-CLOUD 有限全集

必须冻结：

- 63 mutation IDs；
- 10 job IDs；
- 11 import IDs；
- 14 view IDs；
- 每个 registry 的 count 和 SHA-256。

### Authority 有限全集

必须由 migration 和 shipping registry 机械生成：

- 全部 authority entity IDs；
- 全部 authority table IDs；
- 全部 authority manifest relationships；
- count；
- SHA-256。

不得只列 minimum 集合，不得从污染数据库反推 authority baseline。

### Restore 有限全集

必须由 migration 042 动态生成 expected table manifest：

- expected table IDs；
- infrastructure allowlist；
- forbidden table IDs；
- count；
- SHA-256。

当前任何派生数量，包括 `86`，都只能进入 checkpoint，不得成为计划永久常量。

### Performance 有限全集

必须冻结 5 个 collector IDs、count 和 SHA-256：

1. PostgreSQL projection/server collector；
2. 真实 Qt client collector；
3. production query-plan collector；
4. synthetic-2x query-plan collector；
5. unified performance fan-in/evaluator。

### Release readiness 有限全集

必须冻结：

- 34 个 sanity-check IDs；
- application restore gate IDs；
- performance gate IDs；
- full quality gate IDs；
- build gate IDs；
- signed-GUI gate IDs；
- production deploy/smoke IDs；
- 8443 sequence IDs；
- feed/post-promote IDs；
- main/tag/GitHub Release IDs；
- terminal manifest IDs；
- 各自 count 和 SHA-256。

任何全集、ID、count、来源或 SHA 未冻结时，不得进入 Phase 2D 或 Phase 2F。

## Phase 2D — COLLECT-ALL DISCOVERY

在冻结 universe 上并行完成所有仍可安全验证的 surface：

- Semantic；
- PRODUCT inventory 和 behavior；
- FULL-CLOUD 63/10/11/14；
- Authority；
- Restore readiness；
- Performance readiness；
- Release readiness。

每个 mutable scenario 必须从同一绑定的 clean baseline 生成任务独占 clone，并使用：

- 独立数据库；
- 独立端口；
- 独立 token/session；
- 独立 DSN；
- 独立且此前不存在的 repo 外输出目录。

Phase 2A–2E 期间：

- 不修改业务语义或 shipping 产品代码；
- 仅允许 2A 授权的 diagnostic/preflight/runner foundation 改动；
- 允许写入任务独占的本机 disposable PostgreSQL；
- 允许写入 repo 外诊断输出；
- 不得访问生产；
- 不得改变 authority inputs；
- 不得 commit、stage、创建 H 或 archive；
- 不得运行正式 producer、terminal、performance、build 或 release；
- 不得在 discovery 中修复任何 RED；
- 所有独立 surface 必须先完成发现，再统一 fan-in。

## Collect-all 机械合同

每个 collector 必须返回：

```text
expected_ids
visited_ids
missing_ids
input_count
visited_count
failure_count
uncovered_count
technical_errors
semantic_differences
root_cause_batches
collect_all_complete
```

硬门：

```text
expected_ids == visited_ids
missing_ids == []
uncovered_count == 0
collect_all_complete == true
```

collector 必须分别统计：

- collector crash；
- environment RED；
- semantic/business RED；
- blocked dependencies。

每个 blocked 项必须记录精确依赖。

六个顶层 terminal 家族必须共享参数化 collect-all 负测；低层 validator 不重复建设。
共享参数化合同必须在每个顶层家族同时注入至少两个互相独立的失败，证明：

- 第一项 RED 不阻止后续独立检查；
- 同一收据同时报告两项失败；
- 不首项退出；
- total、visited、failure、blocked 和 uncovered 计数完整；
- `collect_all_complete` 只在全集真正访问完成时为 true。

任一顶层 terminal 家族不满足该合同，不得进入 Phase 2E、Phase 2F、Phase 3 或正式 Phase 4–7。

## Phase 2E — ALL_DISCOVERABLE_RED_FANIN_COMPLETE

只有全部冻结全集满足 collect-all 机械合同后，才允许形成统一 fan-in。

fan-in 必须包含：

```text
surface
inventory_hash
total
visited
green
red
blocked
collector_crash
environment_red
semantic_or_business_red
root_cause_cluster
representative_keys
unified_remediation
affected_files
affected_tests
affected_terminals
```

必须完整汇总：

- database provenance；
- authority binding；
- worker/job execution；
- output/port/token/session/DSN；
- preflight coverage；
- runner collect-all；
- Semantic；
- PRODUCT；
- FULL-CLOUD；
- Restore；
- Performance readiness；
- Release readiness。

发现阶段到此冻结。`ALL_DISCOVERABLE_RED_FANIN_COMPLETE` 完成前不得修改任何业务或
shipping 产品代码。

## 并行合同

- 静态、只读且相互独立的 diagnostic surface 允许并行；
- 有状态 collector 只有在 DB、port、token/session、DSN 和输出目录全部独立时才可并行；
- 共用数据库的 mutation/job 不得并行；
- 正式性能必须独占运行；
- 多智能体只允许并行诊断；
- 只有主窗口可以修改共享 worktree；
- 多智能体不得分别形成补丁、提交或 H。

## Phase 2F — ONE IMPLEMENTATION BATCH

只有 `ALL_DISCOVERABLE_RED_FANIN_COMPLETE` 后才允许进入 2F。

2F 必须：

1. 按共同根因形成一份完整修复清单；
2. 只纳入方向唯一且已有权威决定的根因；
3. 一次解决全部方向唯一的根因；
4. 对真正业务歧义一次性输出 `USER_INPUT_REQUIRED`，不得猜测；
5. 不得一个 RED 一次修复；
6. 不得中途 commit、stage、创建 H 或 archive；
7. 不得中途重跑正式 producer；
8. 测试由共同根因和真实用户入口驱动，优先扩展现有测试文件；不得把原列表解释为每项都要新建测试文件；
9. 只有主窗口修改共享 worktree。

2F 的唯一实现内容包括下列 A–H。仅其中 diagnostic/preflight/runner foundation 部分
可在 2A 实施；其他内容在 2E 完成前不得修改。

### A. 组合 Oracle 与 BUSINESS Gate

扩展现有 semantic evidence 入口，不新建平行 runner：

- 2.1.27 只生成冻结识别结果；
- 冻结识别交给 exact 2.2.0 P1 拆分、合同、财务、lifecycle、AI 和视图逻辑；
- approved 2.2.2 override 最后应用；
- `release_2_2_1_provisional_delta_manifest` 只作共同 release/product 防回归保护与
  调查 binding；
- `release_2_2_1_binary_asset_reference` 只证明资产身份；
- 两种 2.2.1 provenance 均不进入或改变 BUSINESS Oracle；
- 每条规则记录完整 Oracle profile、base 和 override 顺序；
- 14 视图按字段来源组合，不能让一个 legacy adapter 代表全部规则；
- 实际 14-view 走 shipping `/runtime/snapshots/manifest` →
  `/runtime/snapshots`，重新计算 payload hash，记录真实 detail/footer/summary/
  widget/revision/hash；
- actual canonical surface 必须由 Gate/evidence validator 从原始 rows、
  presentation、financial contract 和 manifest binding 独立重建；
- 不得信任 producer 自报的 bridge hash；
- Gate 同时硬校验 composite Oracle-normalized views 和 actual canonical surface；
- synthetic PG/oracle rows 只可作诊断，不能替代实际用户界面值；
- `payment`、`metrics` 必须绑定各自完整 native runtime rows；
- `project_budget`、`cost_report` 必须绑定各自完整 widget payload；
- 四者均不得复制 `cost_summary`；
- 每个 ViewMode 的稳定记录身份和所需金额/correctness 字段必须完整；
- 缺字段、重复/缺失 identity、结构错误或所需 row/widget 对账失败均进入
  `uncovered` 并技术 RED，禁止补零；
- Legacy 与 Cloud 的业务 surface 相等即可；
- 不要求两个体系的 revision 数字相同；
- Cloud manifest/snapshot/双客户端 revision/hash 必须严格一致；
- content hash 必须由 Gate 对 detail+footer+summary 重新计算；
- uncovered、首项退出或部分读取均为技术 RED。

正式 runner：

- source count 固定 24,295 / 2,770 / 3,620 / 30,685；
- `--source-archive` 为真实文件，runner 自己计算 SHA；
- checkout HEAD/tree 必须等于 binding；
- 输出路径必须不存在；
- formal Cloud 必须包含 disposable PostgreSQL binding。

### B. Ramp parser、身份与 reconciliation

两个 form 各自验证 header profile，再标准化为同一 `CanonicalRampRow`：

- `other_ramp`
- `construction_ramp`

`form_key` 不进入 transaction parent、fingerprint 或 record key。

解析：

- `Receipts Link` 必填；
- `Transaction Link` 可选；
- 两者同时存在但不同，preview RED；
- 未知列只进入 `raw_row_hash`；
- duplicate header、alias 冲突、缺必填列均 fail-closed；
- 不修改 frozen transformer。

匹配顺序：

1. 相同 Link 父身份下，先按 `canonical_content_hash` 和 occurrence 精确 multiset 匹配；
2. 精确行复用 record key；
3. 未匹配项按九项 fingerprint 分组；
4. 只有一对一且 Link 不冲突才允许同一行内容变更；
5. 多对多、一对多、多对一和 duplicate ambiguity 进入 preview resolution；
6. 用户可配对、作为新记录或取消；
7. 提交配对或“作为新记录”resolution 后，服务端重新计算并返回新的 preview
   token、plan hash、人工影响和逐叶金额计划；
8. 用户第二次看到并确认 refreshed preview 前不得写入；
9. 未解决或仍绑定旧 preview 的请求不得 confirm；
10. 新记录只分配新的最大 occurrence；
11. retired occurrence 不得给无关新行复用。

完整相同重传可生成 attempt/receipt/audit，但不得新增 source row、业务 revision、
projection 或 job，也不得改变 canonical snapshot hash。

### C. 人工修改、金额变化与退休

人工 overlay 永不物理删除或被 source import 覆盖。

比例重算必须全部满足：

1. Link 父身份相同；
2. fingerprint 相同；
3. 可机械确认一对一；
4. 只有 amount 变化；
5. old amount 非零；
6. 活跃人工叶金额合计恰等于 old amount；
7. 无 duplicate ambiguity；
8. 用户确认 preview。

使用 `new_amount / old_amount`、2.2.0 Decimal/舍入规则，残差落在
`(sort_order,row_id)` 最后一片叶。项目、成本码、合同、动态开关、人工识别和树结构
保持不变；audit 记录完整旧/新/比例/残差。

不满足时阻止 confirm，不得自动删旧增新。

缺失旧行只在同 form provenance 下 retired，从 active 投影/汇总/普通编辑移除，
overlay 变为 `inactive_due_to_source_retirement`；历史、revision、audit 和恢复信息
保留。只有精确原身份重新出现才恢复同一 record key 和人工状态。

Preview 必须逐项展示 retire rows 和 `manual_overlay_impacts`。用户对完整 preview 的
一次 confirm 即授权执行其中列明的同-form retirement；不再新增或等待第二套逐行
retire-only UI。若 preview 未完整展示人工影响，属于实现 RED，不得重新询问业务规则。

### D. UI 与导入帮助

```text
选择 Ramp form
→ 选择完整 CSV/XLSX/ZIP
→ 云端 preview
→ 查看既有/新增/修改/退休/歧义/人工影响
→ 解决歧义
→ confirm
→ PostgreSQL revision
→ compute jobs
→ 原子刷新
```

UI 只有一个 Ramp form 下拉。导入格式说明覆盖所有正式 import type、两个 Ramp form、
必填表头/别名、Link、完整 form、preview/confirm、duplicate multiset 和人工保护。

### E. PostgreSQL 唯一共享业务权威

- shipping reachability 中 shared-business SQLite read/write/fallback 为零；
- SyncEngine、sync_queue、dead queue、conflict inbox 为零；
- 识别、拆分、合同归属、财务投影和重算仅服务端 job；
- UI 只可在已验证 snapshot 上筛选、排序和格式化；
- 无验证 revision、离线、manifest 不可达或 hash 不符时不显示旧业务数据并禁用编辑。

本地采用表/字段 allowlist：

- 可保留设备设置、语言、窗口布局、凭据引用、加密验证缓存、脱敏诊断、更新元数据和用户导出；
- `translation_cache`、`downloads_index` 只有字段级证明无共享业务内容才允许；
- 不机械删除整个 `costflow.db`。

权限实现和文档必须机械服从 exact 2.2.0：

- UI 可分配角色仅为 `super_admin`、`editor`、`guest`；
- `admin`、`special_editor` 仅作旧账号兼容别名；
- 所有 active 用户可读取全部非隐藏业务数据；
- edit scope 只限制编辑，不限制读取；
- guest 默认只读，但可由明确 per-user rule 授予普通业务 operation；
- 具体 operation 的隐藏、禁用和服务端拒绝行为由冻结 PRODUCT manifest 决定；
- 拒绝不得 silent no-op。

### F. PRODUCT 与 FULL-CLOUD runner

PRODUCT：

- 逐 operation 双版本 Oracle；
- 2.2.0 inventory 只读静态，并分别绑定
  `release_2_2_1_binary_asset_reference` 和
  `release_2_2_1_provisional_delta_manifest`；
- 34 项 delta 必须逐项携带 `protection_basis`；
- 不得把资产级 hash 冒充逐项 binary observation；
- 18 项 `PRESENT_AND_REACHABLE` 必须纳入当前 operation/scenario 保护面；
- 没有逐项 binary receipt 时仍按用户批准保护，但不得标记为 `BINARY_OBSERVED`；
- `PRESENT_BUT_UNREACHABLE`、`DRIFTED`、`UNRESOLVED` 只进入 DISCOVERY
  collect-all，不得在发现阶段直接修复；
- `SUPERSEDED_WITH_APPROVAL`、Oracle 冲突和 approved 2.2.2 supersession 必须按
  已批准分类保留证据，禁止恢复旧行为；
- 2.1.27 immutable evidence 只用于三类识别：
  `old-reference-observations-r2.json`,
  SHA-256 `EB534309F72E65D6AD203A62BAABAE5FB8E7467FA979913D0D3BA75BBC2B5627`；
- 签前 `candidate_behavior` 与签后 `signed_gui_acceptance` 分离；
- runtime asset 机械绑定实际 checkout/archive。

FULL-CLOUD：

- 现有 terminal 增加 prepare 模式，不新增脚本；
- 从 shipping registry 机械生成 63/10/11/14；
- 执行前验证 HEAD/tree；
- 输出目录必须不存在；
- scenario 绑定 30,685 snapshot；
- 两 Ramp form Phase 3 receipt 为 `source_ramp` 补充硬门；
- 不得以 unresolved contract 冒充执行。

### G. 性能、质量、签名与发布入口预修

- acceptance 入口 fan-in projection/server、Qt client、production/2x plans、
  PRODUCT operation×规模×网络；
- 更新所有 30,141 常量为 30,685；
- split 数量绑定 Phase 4 实际 count/hash；
- pre-freeze 绑定 BUSINESS/PRODUCT/FULL-CLOUD/snapshot/migration/runtime；
- Linux collector 重哈希 scenario 和 Gate，并校验其中嵌入的 producer descriptors；
- Windows acceptance 独立重开/重哈希全部 producer 输入；
- `check.ps1` 支持 repo 外 JUnit/evidence；
- 所有正式 JSON 收据为无 BOM UTF-8；
- Windows PowerShell 5.1 写入路径必须被负测；
- performance/query-plan 入口验证 clean exact checkout，不只比较 HEAD/tree；
- application restore 必须绑定外层 dump/image/container/cleanup receipt；
- expected capture 绑定当前 H/30,685 candidate dump，不得锁死历史 dump SHA；
- Build 强制 no-cache、全新目录、禁止 `SkipBuild`；
- Build 开始前即强制三 terminal、restore、performance、full gate 全部同 H；
- signed GUI 记录 PID、映像路径/hash、Authenticode 和 signed manifest，并输出
  Phase 8 全部高风险 GUI check 的机器矩阵；
- application restore 的 expected business table set 必须由 migration 042 和
  expected manifest 机械生成并重哈希，不得硬编码表数量；
- Full Setup 必须作为最终 2.2.2 必需资产进入 signed build、prepared、terminal
  binding，并具有独立 fresh-install/start/login 负测和正式验收；
- production apply 的首个写操作前必须验证真实 backup receipt；
- 部署必须实际应用并回读 migration ledger/schema identity；
- main/tag/GitHub Release 入口必须支持中断后的同 identity 只读回读续跑；
- 不一致时 fail-closed；
- Phase 8 signed GUI 只验本次本地签名资产；
- 禁止在 feed-last 前读取生产 COS feed；
- 禁止把硬编码版本或旧 feed HTTP 200 当作探测结果；
- evaluator 同时要求 BUSINESS、candidate_behavior、FULL-CLOUD、
  current_source_performance、signed build、actual image、signed_gui_acceptance。

发布入口只做 mock/loopback focused 测试，不访问生产：

- deploy 支持真实 build/restart/readback，dry-run 默认零生产 I/O；
- smoke 覆盖 Auth/Business/Admin/AI、真实登录、权限、diagnostics 和 lockout；
- 任何 skip/缺凭据均不得生成 formal ready=true，RED 非零退出；
- 8443 支持 snapshot/close/reopen/readback；
- 完整 provider sequence、中间 reopened readback/探针和最终 closed
  readback/探针必须绑定到 GREEN evidence；
- main ff-only、annotated tag、GitHub Release/readback；
- `release.ps1 Terminal` 必须传 GitHub Release evidence。

### H. Focused tests 与文档

只运行受影响 focused tests、必要静态检查和文档生成；不得运行正式完整门、正式性能、
正式 terminal、正式构建或生产动作。

测试由共同根因和真实用户入口驱动，优先扩展现有测试文件；不得把下列覆盖清单解释为
每项都要新建测试文件。覆盖 parser/header、Link、三 hash、global occurrence、并发锁、
multiset、重传、form retirement、amount-only、歧义、overlay 恢复、Qt→API→PG、
组合 Oracle、PRODUCT、FULL-CLOUD、性能 fan-in、no-cache、signed image、
deploy/smoke/release 负测。

还必须覆盖：

- confirmed complete-form retirement；
- `manual_overlay_impacts`；
- 固定 legacy 3,075/25/1/0 绑定；
- exact 2.2.0 三角色权限；
- 动态 restore table manifest；
- Full Setup required/fresh-install；
- production backup/migration readback；
- same-identity release resume；
- 六个顶层 terminal 家族共享的 collect-all 双独立失败参数化负测；
- expected/visited ID 完整性；
- execution checkpoint identity mismatch；
- `EXECUTION_METHOD_FAILED` 熔断负测。

代码完成后一次运行 `python scripts/gen_docs.py`，同步 T1–T7 触发的 narrative docs；
修正任何把 confirmed-preview retirement 写成“仍等待批准的 retire-only UI”的叙述；
这是文档漂移，不是新的业务停止条件。不修改 frozen transformer，不把逻辑放入
`CostFlow.py`。

## Phase 2G — FULL DIAGNOSTIC RECHECK

2F 完成后，必须使用 Phase 2C 冻结的相同 universe，完整重跑：

- Semantic 全集；
- PRODUCT operation/scenario 全集；
- FULL-CLOUD 63/10/11/14；
- Authority 全集；
- Restore readiness；
- 5 个 Performance readiness collectors；
- 34 个 Release sanity checks 和全部后续 gate readiness。

该完整 Diagnostic Recheck 是修复后的唯一一次统一复查。Discovery 中已经成功的
surface 不得仅因另一 surface 失败而在 2G 前额外重跑。

每个 collector 必须再次满足：

```text
expected_ids == visited_ids
missing_ids == []
uncovered_count == 0
collect_all_complete == true
```

只有以下条件全部满足，才允许进入 Phase 3：

- foundation provenance GREEN；
- authority binding complete；
- database provenance clean；
- worker/job execution coverage complete；
- output/port/token/session/DSN isolation GREEN；
- runner 不首项退出；
- 全部方向唯一根因验证完成；
- 无 readiness 类 RED；
- 无未汇总的新业务 RED；
- replacement-H budget remaining = 1；
- source-archive budget remaining = 1。

# Phase 2 熔断器

以 `b755a29192621fa8537ad6455881a6874f9dfb5d` 作为本轮自动执行预算锚点；该值只定义
预算起点，不替代 execution checkpoint 中的动态 HEAD/tree 身份。

自动执行预算最多：

- 一个共同实现批次；
- 一个替代 exact H；
- 一份 source archive。

实际预算剩余值只记录在 execution checkpoint。

如果 Phase 2G 或替代 exact H 的正式执行再次出现以下本应由 foundation/discovery
提前发现的问题：

- database provenance 污染；
- authority binding 不完整；
- worker/job 执行缺口；
- output/port/token/session/DSN 错误；
- preflight 覆盖不完整；
- runner 首项退出；
- expected IDs 未全部 visited；
- `missing_ids` 非空；
- `uncovered_count` 非零；
- `collect_all_complete=false`；

必须返回：

```text
EXECUTION_METHOD_FAILED
```

并立即停止。不得：

- 自动修复；
- 创建第二个替代 H；
- 创建第二份 source archive；
- 重跑 producer；
- 重新进入新的实现循环。

如果出现确实无法在此前有限诊断中暴露的新业务 RED，必须完成所有仍有效 collector 的
fan-in，返回：

```text
NEW_FORMAL_RED_FANIN_COMPLETE
```

然后停止等待用户决定；不得自动进入新的 H 循环。

# Phase 3 — 两份真实 Ramp focused staging 与唯一计划成功 exact H

## 固定输入

| 文件 | Form | 数据行 | SHA-256 |
|---|---|---:|---|
| `C:\Users\thuai\Desktop\download1.csv` | `other_ramp` | 3,100 | `05F88BBC9A394442F4B34A0528CFC8FAE74C7628BFE5694E5BCF657DB565C3B6` |
| `C:\Users\thuai\Desktop\download2.csv` | `construction_ramp` | 520 | `E0C16E200573AE6EAA5E371607C3B90E5184DE5EE90C68BB3738ED58C4E095AA` |

已知：

- 3,620/3,620 行有 `Receipts Link`；
- 第二份 520 行有 `Transaction Link`，且 520/520 与 `Receipts Link` 相同；
- 5 个 Link 被 35 行共享，最大 16 行；
- 完整原始内容有 6 组、13 行完全重复；
- Link+九项 fingerprint 后仍有金额不同同组行，必须用 occurrence 保留；
- 固定旧 Ramp 共 3,076 行，其中 3,075 行机械匹配 `other_ramp`，`download1.csv` 另有 25 行新增；
- 唯一未匹配旧行无人工修改；
- `construction_ramp` 与固定旧 Ramp 的 Link、identity 和完整 content 均零交叉。

## 执行前置硬门

Phase 3 只能在 execution checkpoint 明确记录以下状态后开始：

```text
current_state_machine_state = PHASE_2G_COMPLETE
only_allowed_next_action = PHASE_3_ONE_EXACT_H
replacement_h_budget_remaining = 1
source_archive_budget_remaining = 1
```

若任一不符，立即停止。

## 执行

只用本机一次性 Docker PostgreSQL；不连接腾讯云；一次应用 migration 042；使用真实
Qt 用户入口；repo 外全新 evidence 目录。

执行任何 confirm 前，必须按固定旧 snapshot 和两份 CSV 的完整 SHA-256 重新机械验证
上述 3,075/25/1/0 绑定；任一 hash、计数或人工状态不符即 fail-closed，不猜测 form
归属。

1. Qt 选择 `other_ramp` 上传 3,100 行，preview 后 confirm；
2. Qt 选择 `construction_ramp` 上传 520 行，preview 后 confirm；
3. 核对统一 active count=3,620；
4. 分别重传，证明只有 audit receipt，无业务 revision/job/source row；
5. 验证缺 Link、双 Link 不一致、同 Link 多费用、完全重复、amount-only、
   duplicate ambiguity、form omission、retire/restore、人工比例、作为新行；
6. 第二客户端读取同 revision/hash；
7. Qt→API→PG→job→projection→SSE→repaint 完整链。

## Snapshot

```text
Speed    24,295
Payment   2,770
Ramp      3,620
Total    30,685
```

在 dirty staging 阶段记录 CSV hash、form 计数、raw/canonical multiset hash、
record-key multiset、occurrence 分布、canonical snapshot SHA、migration ledger、
preview 和人工迁移 receipt。

dirty staging 阶段不得生成 release source archive。

## 唯一计划成功 exact H

仅当 focused staging 全 GREEN：

1. 汇总原有 dirty diff 与本批修改；
2. docs/generated symbols 同步；
3. 确认没有无关文件；
4. 形成唯一计划成功 exact H；
5. 工作树 clean；
6. 仅从该 exact H 生成一份 release source archive 并计算 SHA；
7. replacement-H budget 变为 0；
8. source-archive budget 变为 0；
9. 后续所有正式 evidence 复用同一 H、同一 tree、同一 snapshot 和同一 source archive；
10. 进入 Phase 4。

正常绿色路径中，Phase 3 之后不得因阶段名称变化创建、amend 或替换 commit，也不得
重新生成 source archive。

若 Phase 3 暴露 readiness 类 RED，触发 `EXECUTION_METHOD_FAILED`。若出现此前有限
诊断确实无法暴露的新业务 RED，完成所有仍有效 collector fan-in 后返回
`NEW_FORMAL_RED_FANIN_COMPLETE` 并停止。

# Phase 4 — 同一 H、同一 snapshot 的正式 BUSINESS terminal

## Phase 4–6 共同执行规则

在共同输入和环境 binding 有效时，Phase 4–6 各 collector 必须使用 Phase 2C 冻结的
`expected_ids`，完整读取、不首项退出，并输出完整 collect-all 合同。

只有：

```text
expected_ids == visited_ids
missing_ids == []
uncovered_count == 0
collect_all_complete == true
```

才可判定技术完成。

该 terminal tranche 结束后一次性汇总共同根因，不得发现一项便修改 H 再运行下一项。

只有仍具有有效前置条件的检查才继续执行；若共同 snapshot、source archive、database
或 release binding 已失效，不运行依赖它们的 downstream collector，不制造无效 evidence。

现有 semantic runner 显式接收 active source、parent amounts、source archive、
2.1.27 recognition root、2.2.0 calculation root、Oracle profile、operation inputs、
runtime scope、disposable PG DSN env、commit/tree/archive/migration/snapshot/runtime
binding 和四个全新输出。

BUSINESS Oracle 仍严格使用 exact 2.1.27 recognition + exact 2.2.0 P1 calculation +
approved 2.2.2 override。

`release_2_2_1_binary_asset_reference` 只证明资产身份；
`release_2_2_1_provisional_delta_manifest` 只作共同 release/product 防回归保护与
调查 binding；两者均不得进入或改变 BUSINESS Oracle。

一次生成 scenario、composite reference、cloud evidence、Gate。不得复用 Phase 0，
不得重跑旧客户端。

必须验证三类识别、2.2.0 split/金额/舍入/人工优先、合同/付款/供应商/项目/成本码、
退款/无合同/承诺、动态排除、守恒、删除恢复/revision/idempotency、AI writeback、
14-view actual+normalized detail/footer/summary/revision/hash、跨视图财务、PostgreSQL
binding、release binding、uncovered=0。

正式未批准差异为零；批准变化/已修 bug 必须 profile 明示。

RED 时：

- 完整读完所有 expected IDs；
- 按共同根因输出；
- 继续完成 Phase 4–6 中所有仍具有效前置条件的签前诊断；
- 不得在 Phase 4、5、6 之间逐项修改 H；
- readiness 类缺口触发 `EXECUTION_METHOD_FAILED`；
- 新业务 RED 完成有效 collector fan-in 后返回 `NEW_FORMAL_RED_FANIN_COMPLETE`；
- 不得自动形成第二个替代 H。

# Phase 5 — 同一 H 的 PRODUCT behavior terminal

参考：

- 功能：2.2.0 基础行为，加 `release_2_2_1_provisional_delta_manifest` 中按逐项
  `protection_basis` 确认应保护的非冲突功能、已发布 bug fix 和架构变化；
- 资产 provenance：`release_2_2_1_binary_asset_reference` 只证明公开资产版本、
  bytes 和 SHA，不自动证明 34 项 delta；
- 三类识别：2.1.27；
- 后续新增/批准：决策台账；
- 不运行、修改、打包或测量旧客户端。

当前 2.2.2 必须覆盖 34 项 provisional delta manifest 中全部应保护的 2.2.1
PRODUCT delta，并逐项验证 `protection_basis`。

没有逐项二进制观察证据时不得使用 `BINARY_OBSERVED`。

明确批准退休、`CONFLICTS_WITH_CONFIRMED_ORACLE` 和 approved 2.2.2 supersession
必须携带对应决策证据，且不得计为 `MISSING_OR_DRIFTED` 或恢复旧行为。

冻结 current operation/scenario manifest 全覆盖菜单、工具栏、右键、14 视图、搜索、
筛选、排序、展开、编辑、增删恢复、Link、复制、11 类导入、导出、中英文、登录、
权限、MFA、Jobs、诊断、revision/hash、双客户端和新增功能。

分类：

- `UNCHANGED`
- `APPROVED_CHANGE`
- `KNOWN_BUG_FIXED`
- `OBSOLETE_LOCAL_ARCHITECTURE`
- `MISSING_OR_DRIFTED`
- `UNRESOLVED`

硬门：

```text
MISSING_OR_DRIFTED = 0
UNRESOLVED = 0
runtime operation coverage = 100%
scenario coverage = 100%
expected_ids == visited_ids
missing_ids == []
uncovered_count = 0
collect_all_complete = true
```

输出为签前 `candidate_behavior`，不要求 signed asset，不冒充 Phase 8。

# Phase 6 — 同一 H 的 FULL-CLOUD authority terminal

prepare 从 shipping registry 机械生成 63 mutations、10 jobs、11 imports、14 views、
A/B/denied 账号、loopback API、disposable PG、source archive、Ramp receipts、
snapshot 和完整 binding；不得手填通过。

## 63/63 mutations

- 真实 PG 写入；
- 权限；
- OCC；
- idempotency；
- revision；
- audit/event；
- readback；
- 零本地写。

## 10/10 jobs

- enqueue；
- lease；
- progress；
- retry；
- dead-letter；
- cancel；
- output revision/hash；
- 不重复。

## 11/11 imports

- 真实 Qt；
- server parser；
- preview；
- confirm；
- PG；
- job；
- 第二客户端；
- Ramp 绑定 Phase 3 两 form receipt。

## 14/14 views

- 相同 scope/revision；
- actual detail/footer/summary/hash；
- 成本非空；
- 财务一致；
- 双客户端 SSE；
- 未验证缓存不展示。

## 零本地权威

- shipping reachability；
- SQLite read/write/fallback=0；
- SyncEngine/sync_queue=0；
- allowlist 字段证据；
- 本地业务计算=0。

正式输出必须写入此前不存在的全新 repo 外目录；目录已存在即技术 RED，禁止覆盖。
输出必须同时包含每个 section 的 machine artifact 和最终 terminal manifest。

所有 FULL-CLOUD collector 必须满足 collect-all 机械合同。

Phase 4–6 全 GREEN 后才称 `parity candidate H`。

`parity candidate H` 是 Phase 3 同一 exact H 的验收状态，不创建新 commit、tree、
source archive 或安装包。

# Phase 7 — 应用恢复、候选审计、正式性能与 release-final H

## A. 应用级恢复

一次性本机 PG 恢复绑定备份，按 migration 042 和 expected manifest 动态生成并验证
全部 CostFlow 业务表，不得硬编码 `43` 或 `86`；验证：

- migration 042；
- rollback/reapply；
- roles/RLS/ACL；
- UUID/MFA 关联但不输出秘密；
- 30,685 snapshot；
- count/hash；
- 生产回滚步骤但不连接生产。

保留 `costflow_business LOGIN`，证明：

- NOSUPERUSER；
- NOCREATEDB；
- NOCREATEROLE；
- NOREPLICATION；
- NOBYPASSRLS。

完整 Supabase 裸机 DR 发版后独立执行。

## B. 候选机器审计

绑定：

- BUSINESS；
- candidate_behavior；
- FULL-CLOUD；
- H/tree/archive；
- migration 042；
- snapshot；
- fixture/runtime；
- restore；
- Phase 4 实际派生 split inventory count/hash；
- 性能精确排程；
- Phase 2C frozen inventory hashes；
- execution checkpoint。

拒绝旧 H/snapshot/evidence 或 inventory mismatch。

## C. 正式性能

正式性能独占运行。

同一 H/archive/snapshot/fixture/disposable PG，一次 fan-in：

1. PostgreSQL projection/server；
2. 真实 Qt client；
3. production query plans；
4. synthetic-2x query plans；
5. 统一 evaluator。

性能 collector 必须从 Phase 4 BUSINESS binding 读取并重哈希同一派生 split
inventory count/hash，再与当前 disposable PG 动态读取结果比较；仅在性能时重新数一份
未绑定 inventory 不构成同源证据。

Linux collectors 重哈希 scenario 和 Gate，并校验其中嵌入的 producer descriptors；
Windows host acceptance 独立重开并重哈希全部 producer 输入。

覆盖：

- 启动；
- 登录；
- 视图；
- 筛选；
- 搜索；
- 排序；
- mutation pending→confirm→repaint；
- SSE/第二客户端；
- jobs；
- 3Mbps/150ms；
- gzip；
- event-loop；
- HTTP 次数/字节；
- query/pool；
- no full recompute；
- no N+1；
- set-based/COPY；
- count/revision/hash parity。

阈值：

- 热 P95≤1s；
- 冷 P95≤3s、max≤5s；
- server confirm P95≤400ms、max≤800ms；
- current repaint P95≤500ms、max≤1s；
- second client P95≤800ms、max≤1.5s；
- incremental projection P95≤500ms、max≤1s；
- progress 至少每 500ms；
- 所有结果/count/hash 一致。

AMBER 不冻结。

任何 readiness/foundation/discovery 类缺口触发 `EXECUTION_METHOD_FAILED`。

若出现此前有限诊断确实无法暴露的新业务或性能 RED，必须完成所有仍有效 collector
fan-in，返回 `NEW_FORMAL_RED_FANIN_COMPLETE` 并停止，不得自动形成第二个替代 H。

性能 GREEN 后，将 Phase 3 的同一 exact H 标记为 `release-final H`。这只是同一
commit 的状态升级，commit/tree/source archive 均不变，不产生中间包。

# Phase 8 — release-final H 的唯一完整门、签名构建和签名字节验收

Phase 8 前不得生成可发布或可签名的 2.2.2 中间安装包。

## A. 唯一完整质量门

一次运行：

```text
powershell -File scripts/check.ps1
```

必须覆盖：

- compile；
- 无 maxfail；
- 8 worker 完整 pytest；
- JUnit；
- ruff；
- `gen_docs.py --check`；
- docs/symbols；
- release binding。

收据包含：

- exact command；
- exit；
- stdout/JUnit SHA；
- H/tree/archive/snapshot/migration/runtime；
- clean tree；
- frozen inventory hashes；
- execution checkpoint identity。

任何 RED 若需代码修改，release-final 状态失效。因本轮替代 H 预算已耗尽，不得自动
修改或创建第二个 H；完成有效 failure fan-in 后按类型返回
`EXECUTION_METHOD_FAILED` 或 `NEW_FORMAL_RED_FANIN_COMPLETE`。

## B. 唯一无缓存签名构建

这是整个计划第一次也是唯一一次计划成功的安装包构建。

必须：

- 全新 build/dist/release；
- 禁止 `SkipBuild`；
- 禁止旧 2.2.2 asset；
- 只读旧包可生成合法 delta；
- 一次 build invocation 生成 executable、portable、setup/full setup；
- Full Setup 非可选，缺失即 RED；
- 验证全部 Authenticode；
- 生成一个不可变 signed release asset set 和 signed manifest；
- 不得为不同验收阶段分别构建资产。

signed manifest 绑定：

- release-final H/tree/archive；
- migration；
- snapshot；
- 三 terminal；
- restore；
- performance；
- full gate；
- signer；
- 每项 size/SHA；
- execution checkpoint；
- frozen inventory hashes。

Build 开始前必须验证三 terminal、restore、current_source_performance 和唯一 full-gate
收据全部同 H；缺一项即零构建技术 RED。

## C. 签名字节 GUI

实际安装并启动签名程序，记录：

- PID；
- 绝对进程映像；
- 映像 SHA；
- Authenticode；
- signed manifest 对应关系；
- 安装/启动收据。

Windows host 重新打开并重哈希全部正式 producer inputs。

覆盖：

- 安装；
- 启动；
- 单实例；
- 最小化恢复；
- 登录；
- 14 视图；
- 菜单；
- 工具栏；
- 右键；
- 搜索；
- 筛选；
- 排序；
- 编辑；
- 删除；
- 恢复；
- Link；
- 复制；
- 11 imports/exports；
- 两 Ramp preview；
- 中英文；
- revision/hash/SSE；
- 错误/diagnostics；
- 轻量性能；
- Full Setup 独立全新安装、启动、登录和签名验证。

轻量性能不替代 Phase 7。

## D. 最终 evaluator

同一 release-final identity 必须同时有：

- BUSINESS；
- candidate_behavior；
- FULL-CLOUD；
- restore；
- current_source_performance；
- quality；
- signed build；
- actual image；
- signed_gui_acceptance。

任一 identity/hash/count/evidence 缺失即 RED。

# Phase 9 — 生产部署、8443、feed-last、main/tag/GitHub Release 与 terminal

只有 Phase 8 全 GREEN 才允许生产。

## 1. 备份与部署

保存生产：

- DB；
- 服务源码/镜像；
- env；
- compose；
- Kong；
- feed；
- 防火墙快照。

对每项备份记录 identity、size/hash/reference 和 readback；任一缺失时不得执行首个
生产写操作。

应用同一 release-final H 的增量 migration，并回读 migration ledger 与 schema identity；
部署 API/worker/SSE；真实 build/restart/readback 镜像、commit、migration、health。

deploy 默认离线 dry-run；只有显式 `--apply`、prod target、operator、rollback evidence、
exact H 才可变更。

## 2. 四入口 smoke

系统 CA/hostname 验证：

- Auth；
- Business API；
- Admin API；
- AI Gateway；
- version/min-client；
- 登录；
- 权限；
- diagnostics。

不可 skip，blocking failure 非零退出。

## 3. 公网 8443

1. provider readback 原始规则 identity/hash；
2. 关闭精确规则；
3. 站外证明不可达；
4. 新域名四入口健康；
5. 快速重开原规则；
6. readback 恢复并记录耗时；
7. 再次关闭；
8. readback 最终关闭；
9. 站外再次证明不可达；
10. 新域名四入口和内部容器再次健康。

最终 public-ingress evidence 必须直接接收并重哈希：

- provider-sequence 收据；
- 每一步 provider readback；
- 中间 reopened snapshot/可达探针；
- 两次 closed snapshot/不可达探针；
- 四入口 smoke。

仅有 close 后状态加一份 rollback/reopen 计划不得 GREEN。

发布结束 8443 必须关闭。身份不明或失败立即停，不盲重试。

## 4. Prepared 与 COS feed-last

Prepared 绑定：

- release identity；
- migration/snapshot；
- 全部 terminal；
- performance/full gate；
- signed assets；
- deploy/smoke；
- final 8443 closed。

逐件上传版本资产并无缓存 HTTP size/hash 回读；全部成功后最后上传
`releases.win.json`。

旧 `release_to_cos.py` 不得作为正式入口。

## 5. Post-promote

feed 可下载后提升 `MIN_CLIENT_VERSION=2.2.2`；宿主机和 Windows Sandbox 从真实 feed
更新；重验：

- 签名；
- 安装；
- 启动；
- 登录；
- 14 视图；
- 四入口。

不得重跑完整 terminal、性能或质量。

## 6. main、tag、GitHub Release

1. main 只 ff-only 到 release-final H；
2. 远端 readback 必须相同；
3. 创建并 push annotated `v2.2.2`；
4. tag message 绑定 prepared/post-promote/assets/H；
5. 创建并回读正式 GitHub Release；
6. 禁止 lightweight tag；
7. 禁止不同 H；
8. 禁止替换资产。

若 tag push、GitHub Release 创建或资产上传中断，必须先只读回读；只有现有 tag、
release 和资产的 H、annotation、size、SHA 全部与预期一致时，才可继续尚未完成的步骤；
不得重复创建、覆盖或替换，任一差异立即停止。

## 7. Terminal manifest

独立且不可覆盖，绑定：

- prepared；
- post-promote；
- main；
- annotated tag；
- GitHub Release；
- release-final H/tree/archive；
- migration；
- 30,685 snapshot；
- signed assets；
- deployment；
- execution checkpoint；
- canonical plan file SHA。

只有全部一致且：

```text
ready = true
```

才可称为 CostFlow 2.2.2 最终全量上云完成。

## 真实 RED、环境阻塞与证据失效

- 读取输入前失败：`ENVIRONMENT_BLOCKED`，记录命令、阶段、exit 和脱敏错误；
- 完整运行后真实差异：RED；
- 任何 RED 先共同根因 fan-in；
- readiness/foundation/discovery 方法缺口触发 `EXECUTION_METHOD_FAILED` 熔断；
- `EXECUTION_METHOD_FAILED` 后不得自动修复或创建第二个替代 H；
- 此前有限诊断无法暴露的新业务 RED 必须先完成仍有效 collector fan-in；
- 新业务 RED 返回 `NEW_FORMAL_RED_FANIN_COMPLETE` 并停止等待用户决定；
- 不得自动进入新的 H 循环；
- tracked code 变化产生新 H 后，旧 H 的 BUSINESS、PRODUCT、FULL-CLOUD、恢复、
  性能、质量、构建和签名证据全部失效；
- 环境阻塞且 tracked source 未变化时，不得创建新 H；
- 禁止修改 evidence release identity；
- 禁止旧 H producer 冒充新 H；
- 生产状态不明先 readback；
- secret emission、不可逆删除、生产 identity mismatch、安全 P0/P1 立即停止。

## 执行预算

以下为正常绿色路径的精确计划次数：

| 项目 | 最大计划次数 |
|---|---:|
| 可见计划到文件镜像 | 1 次，执行模式第一项动作 |
| execution checkpoint 建立 | 1 次，后续仅按状态迁移更新 |
| dirty standalone Gate | 已完成 1 次，不再运行 |
| Phase 2A foundation | 1 次 |
| Phase 2B foundation freeze | 1 次 |
| Phase 2C universe freeze | 1 次 |
| Phase 2D collect-all discovery | 1 次；每个 surface 一次 |
| Phase 2E RED fan-in | 1 次；全部 surface 一个统一 artifact |
| Phase 2F 共同实现批次 | 最多 1 次 |
| Phase 2G 完整诊断复查 | 1 次；一个统一 recheck 结果 |
| 两份真实 Ramp focused staging | 1 次 |
| 替代 exact H | 最多 1 个 |
| exact-H source archive | 最多 1 份 |
| 正式 BUSINESS producer 链 | 1 次 |
| PRODUCT behavior terminal | 1 次 |
| FULL-CLOUD terminal | 1 次 |
| 应用级恢复 | 1 次 |
| 正式性能套件 | 1 次，独占 |
| 完整质量门 | 1 次，仅同一 release-final 状态 H |
| 无缓存签名构建 | 1 次 invocation，生成 1 个不可变正式 asset set |
| 签名字节 GUI | 1 次 |
| 生产部署链 | 1 次 |
| 8443 close/reopen/close | 按 Phase 9 固定序列各 1 次 |
| feed 更新 | 资产验证后 feed 文件 1 次 |
| main/tag/GitHub Release | 各 1 次；中断时仅允许同 identity readback 续跑 |
| terminal manifest | 1 次 |

表中的 `clean parity candidate`、`parity candidate H` 与 `release-final H` 在正常成功
路径上指同一 commit，只表示不同验收状态；Phase 8 前不构建任何中间安装包。

这不是掩盖真实失败的“不准重跑”。其含义是：

- Phase 2A–2G 是同一轮工作的控制状态，不是七个独立工程项目；
- 正常成功路径只形成一个共同实现批次；
- 最多一个替代 exact H；
- 最多一份 source archive；
- 一轮正式 evidence chain；
- 一次最终构建；
- 同一 H 不因计划混乱、逐项修补、重复 producer、重复完整门或重复构建浪费轮次；
- Discovery 只覆盖 Phase 2C 冻结的有限验收全集；
- 已成功 surface 不因其他 surface 失败而额外重跑；
- 中断恢复只从相同输入 hash 的 checkpoint 继续；
- readiness 方法再次失败时熔断；
- 新业务 RED 只 fan-in 并停止，不自动创建新的 H 循环。

# Phase 7R — Release Candidate Closeout（授权修订附录）

本附录替代原 Phase 7 的继续执行方式；Phase 3–6 结论不重新调查。原 Phase 7
证据活动归档为 `METHOD_CAMPAIGN_ABORTED`，全部历史证据保留，但不得继续其
exact-H 重跑循环。本次 Phase 7R 由
`C:\tmp\CostFlow-parity-53377312` 的唯一 writer 在 60 分钟内形成一个真实
GREEN 或 RED terminal。

固定执行规则：

1. 保留 intake 时的完整 dirty diff；核验 workspace、HEAD、dirty 文件和零其他
   writer，并将本附录纳入最终提交。
2. 先运行 `python scripts/gen_docs.py --check`；只有机械必要时才重新生成文档。
3. 对完整 diff 运行一次 `powershell -File scripts/check.ps1`。若首个失败具有唯一
   直接原因且可在 10 分钟内完成一个原子修复，最多允许一次修复和一次完整 gate
   重跑；否则立即形成 Phase 7R RED。
4. gate GREEN 后冻结唯一 commit、tree、source archive 和 binding，不创建第二个 H。
5. 复用现有 Auth、Business API、Admin、worker、TLS shaper 和 disposable
   PostgreSQL；直接 validator 只运行一次，必须核验身份、health、DB fingerprint、
   job consumer 和零残留。
6. 在准确的 4 CPU / 4 GiB 约束下，对 `production`、`synthetic-2x` 与
   `normal`、`3Mbps` 的四个组合各运行一个真实代表样本，覆盖最坏视图、搜索、
   筛选、排序、mutation/SSE、CSV、import/job，以及精确 count/revision/hash。
7. 数据、权限、业务、冷/热加载、confirm、repaint、SSE 和 projection 阈值不变。
   仅冷异步视图 publication 的事件循环门改为 `p95 <= 50 ms`、
   `p99 <= 150 ms`、`max <= 500 ms`；直接用户操作仍为 `max <= 150 ms`。
8. evaluator 只运行一次，并在 T+60 前返回 Phase 7R GREEN 或 RED。GREEN 后进入
   Phase 8；RED 后另开独立修复阶段，Phase 7R 内不得继续循环。
9. 原三样本正式 soak 移至冻结 H 的发布前 canary，可与 Phase 8/9 排队执行；真实
   产品 RED 仍阻止生产发布，但执行环境或证据工具问题不得再次推动产品 H 循环。

# Phase 7S — Release Gate and Certification Stabilization（授权修订附录）

本附录接续 `PHASE7R_TERMINAL_RED`，替代 Phase 7R 的 next action。Phase 7、Phase 7R
和旧 exact-H campaign 均已关闭；Phase 3–6 不重新调查。本阶段只有
`C:\tmp\CostFlow-parity-53377312` 的当前主窗口可以写入，子任务只读。

## Phase 7S 禁止边界

- 不运行 root05 qualification；
- 不运行正式性能或正式 acceptance；
- 不冻结或宣称 release H / release-final；
- 不生成 source archive、安装包或签名资产；
- 不运行 Phase 8、Phase 9 或重新调查 Phase 3–6；
- 不访问或改变生产环境；
- 不把本阶段的 focused、lane 或 composite 结果冒充正式发布证据。

## P/T 双身份合同

后续证据同时直接绑定两个独立身份，Git commit/tree 继续记录但不再单独充当产品身份：

- `P` 是 shipping product/source/migration payload identity。P manifest 的产品集合由
  固定 role-selection policy 产生：根文件 `CostFlow.py`、`CostFlow.spec`、
  `CostFlow.iss`、`requirements.txt`、`velopack_poc/InstallCert.ps1`，以及
  `admin_service/`、`ai_gateway/`、`business_api/`、`config/`、`costflow/`、
  `installer/`、`runtime_hooks/` 下的全部 tracked 文件，但明确排除仅由
  tests/scripts 调用的 evaluator 文件：
  `business_api/authority_mutation_scenarios.py`、
  `business_api/full_cloud_cutover_policy_v1.json`、
  `business_api/performance_evidence_binding.py`、
  `business_api/runtime_security.py`、
  `business_api/semantic_parity.py`、
  `business_api/semantic_parity_matrix_v1.json`、
  `business_api/semantic_parity_producers.py` 和
  `business_api/semantic_view_surface.py`。migration SQL 因位于 `business_api/sql/`
  且不命中排除项而必然进入 P。`velopack_poc/` 的其他文件没有产品构建引用，属于 T。
- `T` 是 tests/runner/evaluator/plan/gate identity，按独立 role-selection policy
  产生：它包含同一 checkout 中不属于 P 的全部 tracked 文件，并显式包含上述
  evaluator-only 排除项。因此测试、
  scripts、CI、pytest 配置、计划、attestation、质量门、文档与开发治理变化都进入 T。
  P/T 在当前 policy 下不重叠，但不能用目录互补关系推断 evaluator 的角色；只有此处
  固定的 path-level 例外可以跨越产品目录边界。
- manifest 条目按规范化 `/` 路径排序，逐项记录 path、bytes 和工作树原始字节
  SHA-256；manifest 使用无 BOM UTF-8、稳定 key 顺序和紧凑 JSON。identity 是 manifest
  canonical payload 的 SHA-256。policy version 和产品集合规则进入 P 的 canonical
  payload，改变分类规则本身也会改变 P。
- 每份 runner、lane、quality 和 terminal evidence 必须直接记录 P/T manifest 的 path、
  bytes、SHA-256 及各自 identity SHA-256，并重哈希验证，禁止 wrapper 后贴。
- 纯测试、runner、evaluator、plan 或 gate 修复必须保持 intake P identity 不变；只有
  明确分类为真实产品修复且相应 focused user-path test 证明 RED→GREEN 时才允许改变 P。
  任一未分类 P 变化立即 RED。

## 原子控制绑定

canonical plan、`docs/plans/COSTFLOW_2_2_2_PLAN_ATTESTATION.md` 和 repo 外唯一
`C:\tmp\costflow-phase7s-stabilization-aeb06a37-20260802-01\CURRENT_EXECUTION_CHECKPOINT.json`
必须在任何测试 gate 前同步到同一个 canonical
logical-text plan SHA-256 和 `PHASE_7S_STABILIZATION`。checkpoint 直接绑定 intake
status/binary diff、P/T manifests、当前 HEAD/tree、dirty manifest 和唯一下一动作。

计划或 attestation 改变后，在二者和 checkpoint 重新同步前禁止运行任何 focused、lane
或 composite gate。每次状态迁移都更新 checkpoint；计划正文不嵌入自身 SHA，计划文件
本身是被哈希对象，attestation/checkpoint 是外部绑定者。

## 三个确定性测试 lane

本地和 CI 使用同一组 pytest markers 与同一 lane 命令：

1. Lane A：`gate_a`，offline、headless、xdist-safe，使用 8 workers 和 `loadfile`；
2. Lane B：`gate_b`，Qt modal、watchdog 与 TLS timing，单进程串行；
3. Lane C：`gate_c`，显式 disposable PostgreSQL integration，单进程串行。

每个 collected test 必须且只能属于一个 lane。真实 PostgreSQL 模块缺少任一明确 DSN 时
必须安全 skip，不得在 import/collection 抛异常；两个 DSN 均明确提供时 C lane 必须真实
执行且零 skip。CI 与本地 composite 不得使用不同分组表达式。

## Phase 7R gate 债 RED→GREEN

只修复 Phase 7R JUnit 已知确定性根因：

- Qt teardown `deleteLater` 测试替身；
- direct CRUD SHA-256 run identity fixtures；
- flow filter、static inventory 与 mapping hash fixtures；
- parity gate fixture drift；
- Qt modal/watchdog 与 TLS timing 串行化；
- Phase 7R JUnit 中其他可确定复现的失败；
- `ruff format --check` 报告的全部文件。

每个根因先串行运行原失败 node 并保存 RED，再做最小修复并运行同一 node 得到 GREEN。
不得删除测试、降低断言或放宽业务合同。

## Event-loop 合同

现有 focused performance runner、receipt 和 evaluator 必须分别保存并校验 samples、p95、
p99、max、max-sample stage 与 sample class：

- `cold_async_publication`：p95 <= 50 ms、p99 <= 150 ms、max <= 500 ms；
- `direct_user_operation`：max <= 150 ms；
- `startup`、`login`、`main_interactive` 保持独立 sample class，不能互相替代；
- construction、configure、直接 HTTP、collector orchestration 与 cleanup 样本不得进入
  `cold_async_publication` 或 `direct_user_operation` 交互分布。

只扩展现有 focused tests；本阶段不启动真实正式性能。

## 固定验证顺序与 terminal

顺序不可改变：

1. 全部受影响 focused tests；
2. Lane A；
3. Lane B；
4. Lane C；
5. Ruff check、Ruff format、compile、`gen_docs.py --check`；
6. 前述全部 GREEN 后，恰好一次 composite `scripts/check.ps1`。

禁止每修一个失败就重跑完整 gate。GREEN 需要三 lane、一次 composite、plan/
attestation/checkpoint、P/T manifests 全部一致，并形成一个 clean stabilization commit/tree。
该 commit/tree 只表示 Phase 7S 工具稳定化，不标记 release-final，不进入正式性能。

若唯一 composite RED，不得运行第二次 composite。必须保存全部失败、分类、focused
reproduction、P/T identity 和精确工件，形成 `PHASE7S_TERMINAL_RED` 后停止；否则形成
`PHASE7S_GATE_GREEN`。两种 terminal 都保持 Phase 8/9、生产和正式性能未启动。

# REMAINING RELEASE PATH SUPERSESSION — REVISED

## 摘要

本 supersession 仅定义后续发布路径，不授权落盘、执行、测试、gate、性能、构建、部署或生产操作，也不修改当前 canonical plan。

只认以下 intake 身份：

- 工作区：`C:\tmp\CostFlow-parity-53377312`
- HEAD：`2c2d1d4143ce4afa35a1938da4e049e542764159`
- tree：`58c96cdb9e0cce3406b304092e15a25c311a26e0`
- clean：`true`
- detached：`true`
- canonical plan SHA-256：`d36ffff67986dce42a3cd64512f27f9f70f5544556afc63d12ee7d345c5ef749`
- intake P：`026f77cbd5d19c90d849e2b065e9ec074c9f0026c88bf906ade1be80d27f9f39`
- intake T：`f96d83102a1e0632ec8083887b4a51122d39fff2c3581bdab1ae5b0cd9b22fb1`

候选后续身份只能从该 HEAD 派生；`local main` 不作为基线。Phase 9 的 main 只作为最终 ff-only 发布目标。

新执行阶段固定命名为：

- `R0_QT_RELIABILITY`
- `R1_PRODUCT_QUALIFICATION`
- `R2_FORMAL_RELEASE`
- `R3_PACKAGE`
- `R4_DEPLOYMENT`

pytest 分组继续只称 Lane A/B/C；不得以 R0/R1/R2 与 pytest lane 混称。

## 1. 冻结历史与裁决定义

### 冻结边界

- Phase 2–6 保持为冻结历史成果；不重新调查、不重跑，也不改写其 Oracle、inventory、receipt 或既有结论。
- Phase 7、7R、7S 均已关闭。其 RED、失败样本、focused reproduction 和 terminal 状态不得被后续 GREEN 冲销。
- 旧 Phase 8/9 尚未启动，因此不存在可复用的当前候选构建、签名、部署或发布证据。
- Phase 2–6 只允许对既有、明确列出的 receipt/manifest/path set 做存在性、bytes、SHA 和既有状态字段校验；不生成新的 compatibility producer，不重新执行其 producer。
- 若当前 P 与 intake P 不相等，或既有冻结 path set 任一项缺失、bytes/SHA 不同，立即停止；不得重开 Phase 2–6。

### 强制裁决

| 裁决 | 精确定义 | 后果 |
|---|---|---|
| `CERTIFICATION_TOOL_BLOCKED` | 身份、checkpoint、DSN、collector、JUnit、事件分类、modal driver、watchdog、receipt 或环境绑定不足以产生可信产品裁决；包括 PostgreSQL skip、未分类 `view_navigation`、deadline、残留线程/进程或样本丢失 | 不得宣称产品 RED/GREEN；只允许修复相应 T/环境并重做受影响资格认证 |
| `PRODUCT_RED` | 工具资格已经成立，且绑定当前 P 的有效真实产品路径违反业务不变量、导航一致性、数据/权限规则或既定性能阈值 | 当前 P 关闭；不得用重跑覆盖。只能形成兼容冻结语义的 P 修复或停止请求新范围 |
| `GATE_GREEN` | 同一最终 H/tree/P/T/checkpoint 下：R0 资格 GREEN、R1 产品资格 GREEN、正式 restore 和 performance GREEN、唯一 formal composite GREEN、Lane C 使用显式双 DSN 且零 skip、tree clean、所有身份与证据闭合 | 仅授权进入 source archive 和 R3 签名构建入口；不等于 package、deployment 或最终 release GREEN |

若工具问题与产品异常同时出现，只有独立、完整、可信的产品证据才能形成 `PRODUCT_RED`；否则主裁决为 `CERTIFICATION_TOOL_BLOCKED`。

### Phase 2–6 既有权威 path set

现有 path set 由两个既有索引封闭，不新增第三个 compatibility manifest：

1. Phase 2G–5 权威索引：

   `C:\tmp\CostFlow-2.2.2-control-b755a291\release-final-controller-20260726-02\PHASE5_TO_PHASE6_NIGHT_SUCCESSOR_HANDOFF_20260728_01.json`

   SHA-256：`61f508e9fe2d5689315c013fb3d9a9054494f0484ee7389aa0acd2359ae4f828`

   只遍历以下固定字段：

   - `phase_authority_chain.phase2G.handoff`
   - `phase_authority_chain.phase3.{result,source_archive,candidate_dump,construction_ramp_formal_receipt,other_ramp_formal_receipt}`
   - `phase_authority_chain.phase4.{result,business_gate,runtime}`
   - `phase_authority_chain.phase5.{result,result_hash_receipt,complete_exact_h_product_gate}`
   - `current_release_artifacts.{source_archive,current_operation_scenario_manifest,runtime_required_manifest,formal_business_consumer_projection,phase4_nonimpact_reuse_receipt,formal_business_rebind_receipt,formal_business_binder_preflight,runtime_projection_prep_receipt,product_fixture}`

2. Phase 6 权威索引：

   `C:\tmp\CostFlow-2.2.2-control-b755a291\release-final-controller-20260726-02\execution-phase6-full-formal-recovery-20260728-01\PHASE6_TASK_RESULT_STRICT_GREEN_RECOVERY.json`

   SHA-256：`36671670e7300f8b60f7135e79757f98209630e656eb84694200c4c5981038f6`

   只遍历以下固定字段：

   - `binding_chain.{scenario,nonimpact_reuse,new_h_rebind,new_h_binder,affected_job_proof,affected_authority_trace}`
   - `formal_terminal.manifest`

   其中 formal terminal 固定为：

   `C:\tmp\CostFlow-2.2.2-control-b755a291\release-final-controller-20260726-02\execution-phase6-full-formal-recovery-20260728-01\formal-full-cloud-terminal-recovery-20260728-01\full-cloud-authority-terminal.json`

   SHA-256：`2a9b60e836c797a5a0c9eab100a9c68e69f16ca9a775efbd68fd8993142c315e`

比较算法固定为：

1. 使用 literal path；禁止 glob、目录最新项选择或扫描后猜测。
2. 先验证两个外层索引自身的 bytes/SHA。
3. 对上述固定字段中的每个 descriptor 验证 path 存在、实际 bytes 与 SHA-256 完全相等。
4. 验证既有状态字段：Phase 2G=`GREEN_FROZEN`、Phase 3=`GREEN`、Phase 4=`GREEN`、Phase 5=`GREEN/strict_green`、Phase 6=`ready=true/terminal_status=GREEN`。
5. 不重新计算业务结果、不重新执行 producer、不生成新的兼容 verdict。
6. 既有 source archive 仅是历史 receipt 的组成部分，不得作为当前 successor 的 release source archive。

## 2. 统一剩余路径

### S0 — Supersession 落盘

S0 只在用户明确批准后执行，且只能：

1. 在 canonical plan 末尾追加本 supersession，不改写 Phase 2–7 历史正文。
2. 同步 `COSTFLOW_2_2_2_PLAN_ATTESTATION.md`。
3. 建立新的 immutable successor checkpoint。
4. 形成一个 clean T-only commit。

S0 的 tracked diff 仅允许 canonical plan 与 plan attestation。不得在 S0：

- 实现 R0 runner；
- 修改测试、gate、performance、package 或 deployment tooling；
- 运行 R0、R1、R2；
- 运行 cheap static、pytest、gate 或性能；
- 生成 source archive；
- 创建通用 P/T v4、component digest、dependency closure 或 compatibility engine。

S0 继续使用现有全局 P/T 算法和 `costflow.phase7s.pt.v3` policy。P equality 基线为：

- manifest：`C:\tmp\costflow-phase7s-stabilization-aeb06a37-20260802-01\identity\P-control-sync.json`
- manifest SHA：`03ec8dfd686de940ac4f324f348c78f1de3a4aa143932a2206241d04923b3c27`
- policy SHA：`3f022501f168849e958f3452d23873aa59b3d9c89a45cbcf4e42cd590bc57ae9`
- file count：`413`
- P identity：`026f77cbd5d19c90d849e2b065e9ec074c9f0026c88bf906ade1be80d27f9f39`

S0 的 P equality 必须证明：

- policy/version/hash 相同；
- 排序后的 P path set 完全相同；
- 413 个 entry 的 `path`、`bytes`、`sha256` 逐项相同；
- 无新增、删除、missing P path；
- canonical payload hash 仍为 intake P。

S0 不验证或生产 Phase 2–6 compatibility；只证明 P equality。T 因计划与 attestation 变化产生新的全局 T。

批准本计划只允许 S0 落盘；R0–R4 仍需分别明确授权。

### R0_QT_RELIABILITY

#### R0-Diagnose

目标是先建立高复现率、RED-capable 的 Qt/modal 诊断闭环。

- 使用约 5 秒的诊断 watchdog；该 watchdog 是附加诊断探针，不替换、不延长正式 timeout/deadline。
- 注入固定、可重放的受控调度压力。
- 完整记录每个 modal 的创建、进入、action、退出、父子关系、Qt thread、Python thread、watchdog、子进程和最终 teardown。
- 对当前已知失败节点运行 20 个受控 fresh-process 诊断样本。
- 高复现率门定义为：至少 16/20 出现同一 modal liveness 根签名。
- 无法达到该复现率时为 `CERTIFICATION_TOOL_BLOCKED`；禁止依据低复现噪声猜测修复。

精确节点为：

`tests/test_signed_gui_acceptance.py::test_perform_qt_action_drives_ramp_form_file_and_preview_cancel`

#### R0-Fix

- 必须先保留 R0-Diagnose 的高复现 RED。
- 再实施最小 Qt gate/tooling 修复；不得改变产品业务语义。
- 不得通过增大正式 timeout、降低断言、忽略残留线程或丢弃失败样本取得 GREEN。
- 使用同一受控压力、同一约 5 秒诊断 watchdog 证明修复后 20/20 不再出现原根签名。
- R0/R1 及 R2/R3/R4 所需的全部已知 tracked tooling 变化必须在最终 T 冻结前完成。

#### Cheap static 与最终 T 冻结

R0-Fix 和 R1 tooling 实现完成、且所有计划中的 gate/package/deployment tooling 变化完成后：

1. 运行一次 final-tooling cheap static：
   - P/T、plan、attestation、checkpoint identity；
   - encoding；
   - Ruff check；
   - Ruff format check；
   - compile；
   - docs/symbols check。
2. cheap static RED 时不得运行资格认证。
3. cheap static GREEN 后冻结最终 T。
4. 从最终 T 冻结起，任何 tracked T 变化都必须发生在资格之前；已经开始资格后不得偷偷修改 T。

#### R0-Qualify

所有资格均绑定同一最终 H/tree/P/T/checkpoint：

- 精确失败节点：`300/300` fresh process；最低合同仍为 `200/200`，本计划采用建议值 `300/300`。
- 整个 `tests/test_signed_gui_acceptance.py`：`30/30` fresh process。
- 完整 Gate B：
  - 正常调度：`20/20` fresh process；
  - 固定受控负载：`20/20` fresh process。

所有样本必须：

- 零 deadline；
- 零残留 Qt/Python/watchdog thread；
- 零残留子进程；
- 零丢弃样本；
- 零缺失日志/receipt；
- modal 序列完整；
- formal timeout/deadline 保持原合同，不得放宽。

失败 attempt 可以继续完成仍安全的样本以收集模式，但已经关闭为 `CERTIFICATION_TOOL_BLOCKED`。诊断性复现不能充当资格证据。

出口：`R0_QT_RELIABILITY_GREEN`。这不是产品 GREEN，也不消费 formal composite。

### R1_PRODUCT_QUALIFICATION

入口：R0 GREEN；相同最终 P/T；cheap-static receipt 仍有效。

环境和路径：

- 仅使用本机一次性真实 PostgreSQL；同时显式提供 runtime/admin DSN。
- SQLite、mock、生产 PostgreSQL、缺 DSN 和任何 skip 均不合格。
- 启动真实 Business API、worker/SSE 和 Qt 客户端，从登录后实际视图入口导航，不允许直接调用 lower-layer 函数代替 UI。
- 绑定既有 30,685 snapshot、migration、fixture 和 expected-view manifest。

固定矩阵：

- 网络：normal、3 Mbps，共 2 个 profile。
- 每个 profile：3 个独立全新客户端 session。
- 每个 session：14 个视图分别执行 cold 与 hot 导航。
- 总计：`2 × 3 × 14 × 2 = 168` 个主导航操作；另由第二客户端回读 revision/hash/count 一致性。

导航分类固定为：

- cold：
  - `direct_user_operation`
  - `cold_async_publication`
  - cold end-to-end
- hot：
  - `direct_user_operation`
  - hot end-to-end
- `startup`、`login`、`main_interactive` 独立采集、独立报告，不混入 cold/hot view-navigation 分布。
- generic `view_navigation` 禁止出现；出现一次即 `CERTIFICATION_TOOL_BLOCKED`。

指标必须分别计算并输出：

- normal profile；
- 3 Mbps profile；
- overall。

两个 profile 必须分别通过；overall 只能作总览，不得用 pooled percentile 掩盖任一 profile RED。

产品阈值：

- direct feedback：`max ≤ 150 ms`
- cold event loop：`p95 ≤ 50 ms`、`p99 ≤ 150 ms`、`max ≤ 500 ms`
- cold end-to-end：`p95 ≤ 3 s`、`max ≤ 5 s`
- hot end-to-end：`p95 ≤ 1 s`
- 14/14 view 的 row count、revision、canonical hash 与第二客户端一致
- 不允许 full recompute、隐藏 fallback、SQLite authority 或静默 stale-row no-op

有效阈值或一致性失败形成 `PRODUCT_RED`；工具、环境、分类或证据不完整形成 `CERTIFICATION_TOOL_BLOCKED`。同一失败 P 的诊断复现不能覆盖 terminal verdict。

R1 最终资格开始后不得再修改 tracked tooling。R1 GREEN 到 formal composite 之间任何 tracked T 变化都是硬停止条件。

出口：`R1_PRODUCT_QUALIFICATION_GREEN`。

### R2_FORMAL_RELEASE

#### R2-Freeze

在 R0/R1 GREEN 后冻结：

- H；
- tree；
- P；
- T；
- canonical plan；
- checkpoint。

此处不生成 source archive。

#### R2-Restore 与 R2-Performance

按旧合同复用：

- 一次应用级 restore，业务表集合由 migration 042 和 expected manifest 动态生成。
- 一次正式性能矩阵：30,685 生产规模与 synthetic 2×，分别运行 normal 和 3 Mbps。
- 覆盖 server confirm、repaint、第二客户端、incremental projection、cold/hot navigation 和五类 event-loop 合同。
- profile 指标分别计算并同时给出 overall；禁止混池掩盖 RED。
- 有效产品阈值失败为 `PRODUCT_RED`；工具/环境失效为 `CERTIFICATION_TOOL_BLOCKED`。
- 不得进入 composite，直到 restore 和 performance 都绑定最终 tuple 且 GREEN。

R2 receipt 此时只绑定 H/tree/P/T/plan/checkpoint；不得伪造尚不存在的 source archive binding。

#### R2 唯一 formal composite

- `scripts/check.ps1 -FormalReceipt` 是唯一执行完整 pytest corpus 的入口。
- 入口必须验证：
  - R0 GREEN；
  - R1 GREEN；
  - restore/performance GREEN；
  - final-tooling cheap-static receipt；
  - H/tree/P/T/plan/checkpoint 未变化；
  - Phase 2–6 固定 path set 仍满足 literal path/bytes/SHA readback。
- 执行顺序固定为：
  1. identity/preflight；
  2. 引用并重哈希 final-tooling cheap-static receipt；
  3. Lane A，一次；
  4. Lane B，一次；
  5. Lane C，一次，必须显式双 DSN、真实执行、零 skip；
  6. JUnit/receipt/postflight/hash。
- 不在 composite 前单独运行完整 Lane A 或 Lane C。
- R0 中 Gate B 的 20/20 + 20/20 是明确的可靠性资格，不是旧式预跑；formal composite 中 Lane B 的一次执行是正式 release gate evidence。
- 每个冻结 tuple 只有一次 formal composite。失败关闭该 tuple；不得对同一 tuple 运行第二次。

全部 GREEN 后形成 `GATE_GREEN`。

#### R2 Source archive

仅在以下全部 GREEN 后生成一次：

- restore；
- formal performance；
- formal composite；
- `GATE_GREEN` identity postflight。

source archive 必须：

- 从同一 clean exact H/tree 生成；
- 绑定 P/T、canonical plan、checkpoint 和 GATE receipt；
- 生成一次且不可覆盖；
- 由独立 readback 验证 archive 中的 commit/tree 与冻结 tuple 相同。

archive 生成失败属于 release-evidence/tool blocker；不得进入 R3。旧 Phase 2–6 source archive 不得复用为本 archive。

### R3_PACKAGE

- 一次 no-cache build invocation，使用全新 build/dist/release 目录。
- 同一 invocation 生成 executable、portable、Setup、Full Setup；Full Setup 缺失即 RED。
- 验证 Authenticode，冻结一个不可覆盖的 signed asset set 和 manifest。
- 实际安装并启动签名字节，验证 PID、映像绝对路径/SHA、签名、登录、14 views、菜单/工具栏/右键、编辑/删除/恢复、11 imports/exports、Ramp preview、中英文、revision/hash/SSE、错误诊断及 Full Setup 新装路径。
- 最终 evaluator 同时绑定：
  - Phase 2–6 固定历史 path set；
  - R0、R1、restore、performance、formal composite；
  - R2 source archive；
  - signed manifest、actual image、signed GUI。
- 构建或签名工具失败不得盲重试。若尚未形成不可变正式 asset set，可在新 T、新 checkpoint 和批准后按固定影响矩阵进入新 tuple；asset set 一旦冻结，任何 P/T 变化均停止并请求 release-line 决策。

出口：`R3_PACKAGE_GREEN`。

### R4_DEPLOYMENT

只有 R3 全 GREEN 且另有明确生产批准后：

1. 保存并回读 DB、服务镜像/源码、env、compose、Kong、feed、防火墙备份。
2. 部署同一 release tuple 的 migration、API、worker、SSE，并回读 migration ledger、schema、image、commit 和 health。
3. 运行 Auth、Business API、Admin API、AI Gateway 四入口 smoke，禁止 skip。
4. 严格执行一次 8443 `关闭 → 站外不可达 → 重开并回读 → 再关闭 → 最终不可达`；身份不明立即停止。
5. Prepared 绑定所有正式证据；先上传并无缓存回读版本资产，最后一次上传 `releases.win.json`。
6. feed 可读后提升 `MIN_CLIENT_VERSION=2.2.2`；宿主机与 Windows Sandbox 从真实 feed 更新，只重验签名、安装、启动、登录、14 views、四入口，不重跑完整 gate/performance。
7. 最后才把远端 main 作为发布目标做 ff-only 到 exact release H；候选从未以 local main 为基线。远端 ancestry/readback 不匹配即停止。
8. 创建 annotated `v2.2.2`、GitHub Release 和资产 readback。中断后只允许同 identity 的只读回读续跑，禁止覆盖或替换。
9. 生成不可覆盖 terminal manifest；只有全部身份一致且 `ready=true` 才称 Phase 8/9 完成。

## 3. 旧证据复用矩阵

| 旧证据 | 当前事实 | 允许复用 | 明确禁止 |
|---|---|---|---|
| Phase 2–6 outcomes | 已冻结 | 业务语义、Oracle、inventory、历史接受结论；直接引用固定既有 path set | 重跑 producer、重新调查、新建 compatibility producer、把旧 H receipt 冒充当前 release evidence |
| Phase 7 | 已关闭的 method campaign | 根因和方法历史 | 重新进入或把后续结果改写为 Phase 7 GREEN |
| Phase 7R terminal | `PHASE7R_TERMINAL_RED.json`, SHA `62280f9fd0cbcaa13b8b6c349d1ca0dc44afa4b3740bf9fad8759e4bb51bfde7` | 13 failures、8 errors、format RED、未冻结 candidate 的历史事实 | 修改、删除、重跑 7R 或改变 terminal verdict |
| Phase 7S pre-composite | Lane A 5504 tests/1 skip；Lane B 33/33；Lane C 24/24 skip；旧 static GREEN | 仅作工具诊断与测试拓扑参考 | 作为 real PostgreSQL、formal gate 或当前 T 的 GREEN |
| Phase 7S composite/terminal | Lane B 1 modal liveness failure；focused reproduction GREEN_NON_REPRODUCED；terminal SHA `b31738265f292b5c96e26286eb77126b6032f6f945e1ca3d58e17ce0dd5be561` | 证明旧 T 的不可靠模式及一次 composite 已消费 | 第二次 Phase 7S composite、以 focused GREEN 冲销 terminal RED |
| 旧 CURRENT checkpoint | SHA `78540927498d9d87b7a98d03a09803477ccf0d1070f887812125d08fed507f6e`，state=`PHASE_7S_TERMINAL_RED` | 新 successor 链的不可变 root predecessor | 覆盖、移动、重命名、删除或把其 state 改为 GREEN |
| 旧 `client-performance.json` | SHA `d051d9e833b711509034844d8982fe5c355238a46842c057d833a3fc6f1ddab7`；`ready=false`；1686 样本；旧 generic `view_navigation` max `284.3831 ms`；9 个 admitted P 路径与当前相同，12 个 T 路径不同 | 导航风险假设、R1 矩阵设计和旧分类缺口 | 当前 `PRODUCT_RED`、当前 GREEN、正式性能或当前 P/T 证据 |
| 当前 intake P | `026f77…f9f39` | S0 逐路径、逐字节 equality 成立时作为 successor P | 仅因 commit/T 变化就猜测 P 未变 |
| 当前 intake T | `f96d83…2fb1` | 历史工具基线和 diff 起点 | R0/R1/R2 的资格证明；supersession/tooling 变化后必须产生新 T |
| 旧 Phase 8/9 evidence | 未启动 | 无 | 宣称已有 package、signed GUI、deployment 或 release evidence |

## 4. 旧 Phase 8/9 条款 supersession matrix

`复用`表示语义不变；`修改`表示旧正文保留但由本节替代其入口或绑定；`废止`只废止未来控制力，不删除历史文字。

| 旧条款 | 处理 | 新控制规则 |
|---|---|---|
| Phase 8 入口“Phase 7 performance GREEN” | 修改 | 改为 R0 GREEN + R1 GREEN + R2 restore/performance/composite GREEN |
| Phase 8A 唯一完整质量门 | 修改 | 移入 R2；保留一次 formal gate；Lane A/B/C 只由 composite 完整执行一次，R0 明确要求的 Gate B 可靠性循环除外；Lane C 双 DSN、零 skip |
| 旧 7S“先完整 A/B/C，再由 composite 重跑” | 废止 | 禁止 standalone 完整 Lane A/C；R0 Gate B 循环仅用于 reliability qualification |
| Phase 8B no-cache signed build | 复用并修改入口 | 移入 R3；source archive 改为 R2 全 GREEN 后、build 前生成一次 |
| Phase 8C signed-byte GUI | 复用 | 移入 R3；仍验证实际签名资产，不能被 R0 source/harness qualification 替代 |
| Phase 8D evaluator | 修改 | 新增全局 P/T、R0、R1、successor checkpoint 和固定 Phase 2–6 path set |
| Phase 9.1 backup/deploy/migration | 复用 | 移入 R4；保持首个生产写前完整备份与 readback |
| Phase 9.2 四入口 smoke | 复用 | 仍不可 skip |
| Phase 9.3 8443 固定序列 | 复用 | 仍只执行一次 close/reopen/close，失败不盲重试 |
| Phase 9.4 Prepared/feed-last | 修改 | Prepared 增加全局 P/T、R0/R1/GATE 和 successor 链；feed 仍最后上传 |
| Phase 9.5 post-promote | 复用 | 仍只重验宿主机/Sandbox 路径，不重复 gate/performance |
| Phase 9.6 main/tag/GitHub Release | 修改 | main 仅为最后的远端 ff-only 目标，明确禁止把 local main 当候选基线 |
| Phase 9.7 terminal manifest | 修改 | 增加 predecessor checkpoint、完整 supersedes 链、全局 P/T、R0/R1/GATE receipts |
| 旧 Phase 7R/7S next action | 废止 | terminal state 保留；未来 next action 由新 successor checkpoint 独占 |
| 旧“tracked change 后 Phase 2–6 全失效” | 修改 | T-only 永不重开 Phase 2–6；P 不相等时直接停止，不自动重跑历史阶段 |
| 旧 Phase 3/C0 提前 source archive | 修改 | 历史 archive 保留；当前 successor archive 只在 R2 全 GREEN 后生成一次 |

## 5. 全局 P/T 与固定影响矩阵

不新增 P/T v4、component digest、dependency closure 或通用 identity engine。继续使用现有全局 P/T。

每次 tracked change 必须输出可人工审核的：

- before H/tree/P/T；
- after H/tree/P/T；
- 精确 changed-path list；
- 下表唯一 `impact_class`；
- 对应最小重验范围。

| `impact_class` | 固定路径/变化类型 | 最小重验 | 禁止 |
|---|---|---|---|
| `S0_CONTROL_ONLY` | 仅 canonical plan 与 attestation | S0 P equality；尚无资格证据 | 实现 runner、运行 R0/R1/R2 |
| `QT_RELIABILITY_TOOLING` | signed-GUI runner/test、modal/watchdog、Gate B 调度或 lane mapping | cheap static、冻结新 T、完整 R0、R1、R2 | 重开 Phase 2–6 |
| `PRODUCT_QUALIFICATION_TOOLING` | staging performance runner、event-loop classifier、real-PG/navigation collector | cheap static、冻结新 T、完整 R0、R1、R2 | 只重跑 R1 后沿用旧 R0 的不同 T receipt |
| `FORMAL_GATE_TOOLING` | `check.ps1`、Lane A/B/C orchestrator、formal receipt validator、CI gate order | cheap static、冻结新 T、完整 R0、R1、R2 | 在 R1 GREEN 后修改并直接 composite |
| `PACKAGE_TOOLING` | build/sign/asset-manifest tooling | 若发生在资格前则纳入最终 T；若发生在 GATE_GREEN 后则原 tuple 关闭，重新 R0–R2 | 用旧 T 的 GATE_GREEN 构建新 T package |
| `DEPLOYMENT_TOOLING` | deploy/smoke/8443/feed/tag/release tooling | 若发生在资格前则纳入最终 T；若发生在 R3 后则停止并请求新 tuple/release 批准 | 生产中临时改脚本后继续 |
| `ENVIRONMENT_ONLY` | 无 tracked change 的 DSN、进程、机器或临时服务修复 | 只重做受影响资格；旧失败仍保留 | 创建新 P/T 或冲销旧 terminal |
| `P_COMPATIBLE_REPAIR` | P 变化但不改变冻结语义 | 受影响 focused user path、R0、R1、R2 及之后全部证据 | 重开 Phase 2–6、复用旧 package/deploy |
| `P_FROZEN_BOUNDARY_CHANGE` | P 触碰冻结 Oracle/inventory/authority | 无 | 立即 `STOP_OUT_OF_SCOPE` |
| `UNCLASSIFIED` | 无法唯一归类 | 无 | 运行任何昂贵 lane |

强制时间边界：

- 所有已知 tracked T 变化必须在 final-tooling cheap static 和最终 T freeze 前完成。
- R0-Qualify 开始后发生 tracked T 变化，当前资格 tuple 关闭。
- R1 最终资格后至 formal composite 之间禁止任何 tracked tooling 变化。
- formal composite 后发生任何 tracked T 变化，原 `GATE_GREEN` 失效；不得只重跑 package/deployment。
- 任一 T-only 变化都不得重开 Phase 2–6。

## 6. Checkpoint 不可变归档与 supersedes 链

1. 旧文件保持原地、原字节不变：

   `C:\tmp\costflow-phase7s-stabilization-aeb06a37-20260802-01\CURRENT_EXECUTION_CHECKPOINT.json`

2. “归档”通过新 successor 对其绝对路径、字节数、SHA、state、terminal receipt 路径/SHA 进行引用实现；不移动、复制覆盖或改名旧文件。
3. 明确批准后，在 `C:\tmp\costflow-remaining-release-supersession-2c2d1d41-<monotonic-sequence>\` 建立新链；suffix 只通过只读碰撞检查选择首个未使用编号。
4. 首个不可变 `checkpoint-0000.json` 必须包含：
   - `schema=costflow.remaining_release_checkpoint.v1`
   - `state=S0_PLAN_SUPERSESSION_RECORDED`
   - intake W/H/tree/P/T
   - old/new canonical plan SHA
   - approval reference
   - predecessor path/SHA/state
   - Phase 7R/7S terminal path/SHA
   - S0 P equality 结果
   - `supersession_reason`
   - `production_started=false`
   - `only_allowed_next_action=STOP_AWAIT_R0_AUTHORIZATION`
5. `checkpoint-NNNN.json` 永不覆盖；每个记录以 `supersedes.path` 和 `supersedes.sha256` 指向直接前驱，并保留 `root_predecessor` 指向旧 Phase 7S CURRENT。
6. 新目录可有一个原子更新的 `CURRENT.json` 指针，但它只指向最新不可变 checkpoint；旧 Phase 7S CURRENT 永远不变。
7. 每次 P/T 变化记录全局 before/after identity、literal changed paths 和固定 `impact_class`；不记录 component digest。
8. 状态链至少为：

   `S0_PLAN_SUPERSESSION_RECORDED → R0_QT_RELIABILITY_PENDING → R0_QT_RELIABILITY_GREEN → R1_PRODUCT_QUALIFICATION_GREEN → R2_RELEASE_TUPLE_FROZEN → R2_FORMAL_PERFORMANCE_GREEN → GATE_GREEN → R2_SOURCE_ARCHIVE_FROZEN → R3_PACKAGE_GREEN → R4_DEPLOYMENT_GREEN → RELEASE_TERMINAL_READY`

9. `CERTIFICATION_TOOL_BLOCKED` 或 `PRODUCT_RED` 均生成新的不可变 terminal checkpoint，并停止后续转换。

## 7. 失败恢复与硬 stop

| 失败点 | 允许的恢复范围 | Stop 条件 |
|---|---|---|
| Intake/历史 hash 不一致 | 只读复核一次 | 任一 W/H/tree/P/T、receipt 或旧 checkpoint 不一致 |
| S0 P equality | 无自动恢复 | P path/bytes/SHA/identity 任一不同 |
| R0-Diagnose | 改进受控诊断压力或日志，但不得修产品语义 | 无法达到同根签名至少 16/20 |
| R0-Fix | 在同一 RED-capable loop 上最小修复 | 未先证明 RED、放宽 timeout、删除断言或丢弃样本 |
| R0-Qualify | T/环境工具修复、非正式诊断和新 qualification attempt | 不得进入 R1/R2；不得把 focused 单次 GREEN 当资格 |
| R1 工具/环境失败 | 修复受影响 T/DSN/collector；重新 cheap static、冻结 T、从 R0 资格开始 | 无可信产品 verdict |
| R1 有效产品失败 | 仅允许兼容冻结语义的 P 修复计划 | `PRODUCT_RED` 后不得进入 R2 |
| Restore/performance | 收齐仍安全的 artifacts 后分类 | RED 或 tool blocked 均不得进入 composite |
| Formal composite | 保存完整 receipt；关闭 tuple | 同一 tuple 不得第二次 composite |
| R2 source archive | 保留 GATE_GREEN receipt，修复前停止 | 不得进入 R3；不得用旧历史 archive 替代 |
| R3 build/sign | 保留或隔离部分输出；先分类和新 checkpoint | 不得上传；已冻结 asset set 后禁止覆盖 |
| 生产首写前 | 修复备份、secret、identity 或 readback | 任一备份缺失、secret 泄露、identity mismatch |
| 生产首写后 | 先只读 readback；仅同 identity 幂等续跑或按既定 rollback | 状态不明、不可逆删除、安全 P0/P1、8443 identity 不明 |
| Feed/tag/GitHub 中断 | 只读核对现有 H、annotation、size、SHA，继续缺失步骤 | 任一远端对象不一致，禁止覆盖 |
| 发布后 P/T 变化 | 无自动恢复 | 请求新版本/发布线批准 |

## 8. 未来工具测试与验收场景

- 现有 P/T：覆盖路径唯一分类、全局 P equality、未知路径 fail-closed；不新增通用 identity engine。
- R0-Diagnose：受控压力下同根 RED 至少 16/20；完整 modal 状态日志；约 5 秒诊断 watchdog 不改变正式 timeout。
- R0-Fix：同一 RED-capable loop 先 RED 后 20/20 GREEN。
- R0-Qualify：精确节点 300/300、signed-GUI module 30/30、Gate B normal 20/20、Gate B controlled-load 20/20。
- Qt teardown：modal deadline、残留 watchdog、Qt/Python thread、进程异常退出和样本缺失均 fail-closed。
- PostgreSQL qualification：缺任一 DSN 必须形成 `CERTIFICATION_TOOL_BLOCKED`；显式双 DSN 时零 skip。
- Event-loop classifier：cold、hot、startup/login/main_interactive 分类完整且互斥；generic `view_navigation` 必须拒绝。
- Profile aggregation：normal、3 Mbps 分别计算并裁决，同时输出 overall；任一 profile RED 不得被 overall 覆盖。
- Verdict precedence：无效工具证据不能产生产品结论；有效产品 breach 不能被后续 rerun 覆盖。
- Composite guard：R0/R1/restore/performance 未 GREEN 时拒绝启动；同 tuple 第二次 invocation 拒绝；T 变化时拒绝。
- Frozen-history guard：只遍历固定 path set，逐项 bytes/SHA；不得目录扫描、执行 producer 或输出新 compatibility artifact。
- Archive guard：R2 全 GREEN 前拒绝生成；生成后不可覆盖；archive commit/tree 必须等于冻结 tuple。
- Checkpoint chain：旧 CURRENT 字节不变；每个 supersedes SHA 可从 terminal 反向验证到 Phase 7S predecessor。
- Phase 9 resume：partial feed/tag/GitHub 状态只能通过 exact-identity readback 续跑。

## 假设与默认值

- 发布版本保持 `2.2.2`；任何版本变化需要单独批准。
- R0-Diagnose 默认 20 个受控 fresh-process 样本，高复现门为同根 RED 至少 16/20。
- R0-Qualify 采用建议上限：精确节点 300/300；其余固定为 module 30/30、Gate B normal 20/20、controlled-load 20/20。
- 约 5 秒 watchdog 只用于诊断；正式 timeout/deadline 保持原合同，不得放宽。
- R1 固定为 2 个网络 profile、每个 3 个 session、14 views cold/hot，共 168 个主导航操作。
- Phase 9 前的 PostgreSQL 始终是本机 disposable real PostgreSQL，绝不使用生产库。
- 本 supersession 不计划改变产品 API、schema、Oracle 或权限语义；若修复需要这些变化，立即越界停止。
- canonical plan 中旧条款和所有历史 receipt 保留原文；“修改/废止”只通过追加的 supersession authority 生效。

# FINAL EXECUTION ERRATA

本节只追加在最新版 revised supersession 末尾；未涉及的原文保持不变。本节与前文冲突时，以本节为准。本节仍为 planning-only，不授权落盘或执行。

## E1 — S0 post-commit checkpoint binding

S0 顺序固定为：

1. 追加 canonical plan。
2. 同步 attestation。
3. 形成 clean T-only commit。
4. 从 post-commit 工作区重新读取身份。
5. 最后创建 immutable S0 checkpoint。

S0 checkpoint 必须绑定：

- 授权起点 HEAD；
- post-commit H/tree；
- post-commit 全局 P/T v3 identity 及 manifest descriptor；
- canonical plan 的绝对 path、bytes、SHA-256；
- attestation 的绝对 path、bytes、SHA-256；
- attestation 内嵌的 canonical plan SHA-256；
- `git status --short --untracked-files=no` 为空；
- `clean=true`；
- detached 状态。

必须满足三方 plan identity 完全相等：

```text
checkpoint.canonical_plan.sha256
=
actual canonical plan file SHA-256
=
attestation embedded canonical plan SHA-256
```

同时，checkpoint 中 attestation path/bytes/SHA 必须与实际文件相等，checkpoint H/tree/P/T 必须与 post-commit 重新计算值相等。任一不一致时：

```text
S0_GREEN = false
only_allowed_next_action = STOP_S0_BINDING_MISMATCH
```

不得创建 GREEN checkpoint、不得进入 R0。

## E2 — R0-Diagnose 因果证明二选一

R0-Diagnose 的有效 causal proof 满足以下任一条即可：

### A. 高复现统计路径

- 20 个受控 fresh-process 样本；
- 至少 16/20 出现同一 modal-liveness 根签名；
- 完整记录 modal、watchdog、thread、process 和 teardown 状态。

### B. 确定性 causal-harness 路径

- 必须经过真实 production runner 路径，不得使用 toy runner、stub modal 或 lower-layer 直接调用替代；
- 固定 causal injection 下达到 10/10 fresh-process 重现；
- 重现的 invariant 必须与 Phase 7S 归档失败一致：
  - 同一 pytest node/user action；
  - modal 序列未完成；
  - modal-driver deadline/liveness invariant 触发；
  - 对应 watchdog、thread/process 和 teardown 状态可机械对照；
- 不要求 wall-clock 文本完全相同，但 invariant、失败位置和因果注入必须稳定一致。

A 或 B 任一成立，即允许进入 R0-Fix。只有 A、B 都不能成立时，才形成：

```text
CERTIFICATION_TOOL_BLOCKED
```

R0-Fix 后必须用实际成立的同一 causal proof 证明原 invariant 消失，再进入 R0-Qualify。约 5 秒诊断 watchdog 仍不得放宽正式 timeout/deadline。

## E3 — 固定 T stage snapshots

删除以下旧规则：

- R3/R4 的全部 tooling 必须在 R0 前冻结；
- 任一后期 T 变化自动废止并重跑 R0–R2；
- release terminal 必须绑定单一全程不变 T。

继续使用现有全局 P/T v3，不新增 component digest、dependency closure、通用 compatibility 或 identity engine。

固定四个 stage snapshots：

```text
T@R0
T@R1_R2
T@R3
T@R4
```

规则如下：

- R0 receipt 绑定当时的 P 与 `T@R0`。
- R1、restore、performance、formal composite 和 `GATE_GREEN` 绑定 P 与 `T@R1_R2`。
- R1 最终资格至 formal composite 之间，`T@R1_R2` 必须完全不变。
- R3 build/sign/evaluator receipt 绑定 P 与 `T@R3`。
- R4 deploy/promote/tag/release receipt 绑定 P 与 `T@R4`。
- 相邻阶段没有 T 变化时，相邻 snapshot identity 可以相等。
- P 必须在整条 release chain 中保持相同；P 变化继续执行原 P 变化矩阵。

每个 snapshot 必须记录：

- 全局 P/T v3 identity；
- manifest path/bytes/SHA；
- H/tree；
- canonical plan/checkpoint；
- 与前一 snapshot 比较的 literal changed-path list；
- 本阶段人工审核并冻结的 literal `required_path_set`；
- changed-path 与各上游 required-path set 的交集结果。

影响算法固定为：

```text
affected(stage) =
changed_paths ∩ stage.required_path_set != empty
```

- 禁止自动推断 transitive dependency。
- 禁止使用 component hash。
- required-path set 必须在阶段运行前显式列出并人工审核，运行后不得改写。
- canonical plan、attestation、P/T policy、`scripts/phase7s_identity.py` 或 checkpoint identity validator 属于全局控制 required-path set；改变其中任一项视为影响全部阶段。
- 无法唯一归类的 shared path 必须 fail-closed，不得假定 package-only 或 deployment-only。

最小重验规则：

| T 变化 | 上游 required-path 交集 | 重验范围 |
|---|---:|---|
| R0→R1_R2 | 命中 R0 | 重验 R0，再运行 R1/R2 |
| R0→R1_R2 | 未命中 R0 | 保留 R0 receipt；运行 R1/R2 |
| R1_R2→R3 | 仅命中 R3 package set | 保留 R0–R2；只运行 R3 |
| R1_R2→R3 | 命中 R0 或 R1_R2 | 从最早受影响阶段重验 |
| R3→R4 | 仅命中 R4 deployment set | 保留 R0–R3；只运行 R4 |
| R3→R4 | 命中任一上游 set | 从最早受影响阶段重验 |
| changed path 无法分类 | 不确定 | `STOP_UNCLASSIFIED_T_IMPACT` |

因此，严格 package-only 或 deployment-only 的 T 变化不得自动废止 R0–R2。最终 terminal manifest 绑定有序 successor chain：

```text
T@R0 → T@R1_R2 → T@R3 → T@R4
```

并直接绑定每次 transition 的 before/after T、changed paths、required-path intersection 和复用/重验裁决；不得重写任何原始 receipt。

## E4 — 授权 detached baseline

记录以下用户明确授权：

```text
authorized_workspace =
C:\tmp\CostFlow-parity-53377312

authorized_detached_head =
2c2d1d4143ce4afa35a1938da4e049e542764159

authorized_tree =
58c96cdb9e0cce3406b304092e15a25c311a26e0

authorized_head_ahead_of_local_main_commits =
501
```

该 exact detached HEAD 是 successor 唯一授权起点。用户明确禁止：

- refresh 到 local main；
- checkout local main；
- 从 local main 重建候选；
- 因 handoff freshness 规则替换该授权基线；
- 用 local main 的 tree、commit 或工作区生成 S0。

若工作区不再位于该 exact H/tree，必须停止并报告 identity mismatch；不得通过 checkout、reset、merge 或 refresh 自行修复。

后续 successor commits 必须是该授权 HEAD 的直接后继链。Phase 9 的远端 main 仍只在最终发布步骤作为 ff-only 目标，不因此成为候选基线。

# R1 EXECUTION ORDER ERRATA

本节追加在 `FINAL EXECUTION ERRATA` 之后；前文未涉及内容全部保持不变。本节与前文发生冲突时，仅在本节明确列出的 R1 execution-order、tool/environment recovery、T freeze 和 R0 revalidation 范围内以本节为准。

本节仍为 planning-only：

- 不授权修改 canonical plan 或 attestation；
- 不授权修改 runner、test 或文档；
- 不授权创建 checkpoint、receipt 或 artifact；
- 不授权运行 readiness、R0、R1、cheap static、性能或环境操作；
- 不授权派发 TASK；
- 不授权进入 R2–R4。

## R1E1 — 当前机械锚点与不可变失败证据

本修订的 planning anchor 为：

```text
workspace =
C:\tmp\CostFlow-parity-53377312

H =
3b81b248c6f25500f565d4bdedfad1c4b5c0039e

tree =
c1edf447e350d069b4c22930743c0b82e298491d

clean =
true

detached =
true

P =
63571feecc46eb21e7fd4aa94e862a49e74b99d6bb738097537369cc18f4b1c1

current_predecessor_T_at_R1_R2 =
f0723041237dec07e9d08ad65c7a24304ee976d074d2adf7b45b68c40fbdc08d
```

当前 canonical control identity 为：

```text
canonical_plan.path =
C:\tmp\CostFlow-parity-53377312\docs\plans\COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md

canonical_plan.bytes =
120968

canonical_plan.sha256 =
0788b1691ba0dba8a65eb44b4c83e64a41f4630a9f3e98c371545f0bfff37d63

attestation.path =
C:\tmp\CostFlow-parity-53377312\docs\plans\COSTFLOW_2_2_2_PLAN_ATTESTATION.md

attestation.bytes =
17320

attestation.sha256 =
00380ebaefa09ae299a988965f2ace40f33d8a5b84fd68ad3acb348c03748913

attestation.embedded_plan_sha256 =
0788b1691ba0dba8a65eb44b4c83e64a41f4630a9f3e98c371545f0bfff37d63
```

当前 authority checkpoint 保持不可变：

```text
path =
C:\tmp\costflow-remaining-release-supersession-2c2d1d41-01\checkpoint-0016.json

bytes =
3140

sha256 =
74b8b2c7f2f7fe7fb090ddd50d0294f244f946c3f7d9692382799cc10560aea2

state =
CERTIFICATION_TOOL_BLOCKED

reason =
R1_FROZEN_ENTRYPOINT_MISSING_REQUIRED_CONTROL_ARGUMENTS

formal_R1_started =
false
```

两份最新 R1 terminal evidence 均保留原字节、原 verdict，不得覆盖或改写：

| Receipt | Bytes | SHA-256 | Reason | 裁决边界 |
|---|---:|---|---|---|
| `C:\tmp\costflow-r1-product-qualification-terminal-3b81b248-20260802-02\CERTIFICATION_TOOL_BLOCKED.json` | 5176 | `f670ccb618ec75d9dabff3cc05b552189135c89665ab07663edc038d66b45215` | `R1_REAL_AUTH_TLS_SHAPER_SESSION_ENVIRONMENT_NOT_PROVISIONED` | 工具/环境失败；没有可信产品 verdict |
| `C:\tmp\costflow-r1-product-qualification-terminal-3b81b248-20260802-03\CERTIFICATION_TOOL_BLOCKED.json` | 5217 | `5948a45bcc3b6b9f43e8d6bbeaeac88a4159b7f66824c4c4d95cf071d5160d68` | `R1_FROZEN_ENTRYPOINT_MISSING_REQUIRED_CONTROL_ARGUMENTS` | 正式 CLI 未接入必需 control 参数；`formal_R1_started=false` |

以上失败不能被删除或冲销，但可作为 canonical“R1 工具/环境失败”恢复条款的直接前驱证据。

任何后续落盘或执行窗口都必须重新读取实际身份。若实际 H/tree/P、clean、detached、checkpoint bytes/SHA 或 predecessor chain 与本锚点不一致，立即：

```text
STOP_R1_EXECUTION_ORDER_ANCHOR_MISMATCH
```

不得 checkout、reset、merge、refresh 或从 local main 修复。

## R1E2 — 阶段边界与恢复授权来源

正式 release stage 仍然只有：

```text
R0_QT_RELIABILITY
R1_PRODUCT_QUALIFICATION
R2_FORMAL_RELEASE
R3_PACKAGE
R4_DEPLOYMENT
```

不得新增 `E0`、pre-R1 stage、readiness stage 或任何其他 release stage。

本节新增的“R1资格前工具/环境就绪活动”：

- 只是 `R1_PRODUCT_QUALIFICATION` 内部的恢复活动；
- 由 canonical plan 第 7 节“R1 工具/环境失败”恢复条款授权；
- 只用于证明正式 R1 runner 和真实环境已经具备可执行能力；
- 不是正式 R1；
- 不产生 `PRODUCT_RED`；
- 不产生 `R1_PRODUCT_QUALIFICATION_GREEN`；
- 不消费正式 168-operation qualification；
- 不改变 R0、R1、R2 的 stage 名称；
- 不授权 R2–R4。

后续实际执行仍必须由用户单独、hash-bound、单阶段授权。Remaining Release Controller 继续只读，且同一时刻最多一个 writer。

## R1E3 — R1资格前工具/环境就绪活动的 tracked scope

该恢复活动只允许修改以下既有 tracked 文件：

```text
scripts/phase9_staging_client_performance.py
tests/test_phase9_staging_client_performance.py
tests/test_phase9_staging_client_transport_timeout.py
docs/DEVELOPMENT.md
```

其中：

- `tests/test_phase9_staging_client_transport_timeout.py` 只在 TLS、total-deadline 或 transport-agnostic shaping 接线确实需要同步时修改；
- `docs/DEVELOPMENT.md` 只做 runner CLI、真实登录/session、network-profile 和 R1 execution order 的必要最小同步；
- 不得修改 canonical plan 或 attestation 作为 tooling commit 的一部分；
- 不得修改 `scripts/phase7s_event_loop_contract.py`、P/T policy、identity validator、R0 modal tooling、产品代码或任何 P path；
- 不得新增 tracked script、test file、framework、scaffold、general identity engine、component digest 或 dependency engine；
- 不得新增通用 environment orchestrator；
- 不得把临时诊断 artifact 加入 Git。

若需要修改上述四个路径之外的任何 tracked path，立即：

```text
STOP_R1_READINESS_SCOPE_EXPANSION_REQUIRED
```

并报告精确路径，不得自行扩大范围。

### 快速 RED-capable focused loop

在真实 canary 前，必须先在既有 focused test 文件内建立快速、确定性的 RED-capable contract loop，至少覆盖：

1. 真实 subprocess CLI 接受并传递 R1 必需的 plan/checkpoint/P/T control 参数；当前缺失参数必须先形成 RED。
2. `--r1-readiness-canary` 与 `--r1-product-qualification` 互斥。
3. readiness 模式允许由既有 exact-dirty admission 绑定已授权 dirty bytes/diff；formal 模式继续要求 clean exact-H。
4. primary client 在真实 login 前没有可用 authenticated token。
5. login 响应产生的 token、account、org/project scope 被绑定并用于后续 heartbeat/session registration。
6. 相同用户账号可以建立多个不同 session；session identity 必须唯一。
7. HTTPS CONNECT 与 external shaper 两类 transport 均可满足同一 network-profile evidence contract。
8. canary 只形成四个 primary operations，并保持 `formal_R1_started=false`。
9. 正式 168-operation invocation 真正开始前，`formal_R1_started` 不能变为 `true`。
10. teardown、deadline、secret redaction 和失败 evidence 保持 fail-closed。

focused unit test 可以隔离外部依赖，但不得被当作真实 readiness evidence。真实 readiness 必须另外经过下节定义的 subprocess CLI 和真实环境。

## R1E4 — 真实 CLI 与有界 dirty-readiness 证明

### 公开 CLI 接线

现有 runner 增加内部模式参数：

```text
--r1-readiness-canary
```

该参数只是现有 runner 的非正式诊断模式，不是新 stage。

`--r1-readiness-canary` 与现有：

```text
--r1-product-qualification
```

必须互斥。

两个 R1 模式都必须通过真实 argparse 入口接收并绑定：

```text
--r1-control-evidence
--snapshot-dump
--product-fixture
--import-fixture-manifest
--runtime-manifest
--canonical-plan
--checkpoint
--p-manifest
--t-manifest
```

并继续接收既有：

```text
--business-scenario
--business-gate
--scenario
--normal-network-evidence
--weak-network-evidence
--output
--stage-evidence
--timeout-seconds
```

readiness dirty attempt 额外复用既有：

```text
--qualification-admission
--samples 1
```

不得新增第二个 runner 或 wrapper script。

### 唯一有效 readiness 入口

每次 readiness 证明必须通过真实 subprocess 命令：

```text
python scripts/phase9_staging_client_performance.py ...
```

并显式传入上述全部适用参数。

禁止：

- monkeypatch `_parser`；
- monkeypatch `_live_measure_r1`；
- 直接调用 `_load_r1_control`、`_run_r1_navigation_matrix` 或其他内部函数充当 readiness；
- 通过 pytest fake client、stub service、mock PostgreSQL 或 lower-layer direct call 替代 CLI；
- 仅凭 `--help` 或 parser unit test 宣称 ready；
- 把 focused test GREEN 当作真实 canary GREEN。

### Dirty bytes/diff admission

readiness 模式允许在 final T freeze 前对已授权 dirty tooling 进行非正式诊断，但每次 attempt 必须复用既有 exact-dirty admission 机制，机械绑定：

- base H/tree；
- dirty status 的完整 literal path list；
- 每个 dirty tracked file 的 path、bytes、SHA-256；
- `git diff --binary --no-ext-diff` 的 bytes 和 SHA-256；
- runner bytes/SHA；
- CLI argv 的 secret-free hash；
- environment descriptor 的 secret-free hash；
- 唯一 output/stage-log path；
- `formal_R1_started=false`。

不得修改或扩展为通用 identity engine。admission manifest 必须位于仓库外，不得成为 tracked file。

### 有界诊断预算

readiness attempt 最多三次：

```text
maximum_readiness_attempts = 3
```

每次必须使用唯一、不覆盖的 output 和 stage log。

仅允许围绕以下工具能力修复：

- CLI 参数和 control binding；
- collector 接线；
- runtime/admin DSN；
- authentication；
- Business API 与 worker/SSE readiness；
- fresh login/session；
- network-profile shaping；
- TLS route；
- teardown、deadline 与 residual cleanup。

禁止：

- 使用完整 R0 或正式 R1 作为开发循环；
- 重复正式资格；
- 为了继续尝试而新增框架、runner 或环境 scaffold；
- 在三次失败后继续第四次；
- 把 canary 观察到的性能数值升级为产品裁决。

三次内仍无法建立有效 readiness 时，形成新的不可变：

```text
verdict = CERTIFICATION_TOOL_BLOCKED
product_verdict = null
formal_R1_started = false
only_allowed_next_action = STOP_R1_READINESS_BUDGET_EXHAUSTED
```

并停止，不得冻结 T、重验 R0 或运行正式 R1。

## R1E5 — 最小真实 canary

### 固定矩阵

readiness canary 固定为：

- profile：`normal`、`3Mbps`；
- 每个 profile 一个 primary fresh session；
- 固定真实 view：`cost_summary`；
- 每个 profile：
  - 一次 cold Qt home-view button navigation；
  - 一次 hot Qt home-view button navigation；
- primary operation 总数恰好：

```text
2 profiles × 1 session × 1 view × 2 temperatures = 4
```

- 每个 profile 另有一个独立 readback client；
- 每个 profile 在 hot 完成后，对最终 UI publication 做一次第二客户端：
  - `row_count`
  - `revision`
  - `canonical_hash`
  回读和一致性比较。

readback 不计入四个 primary operations。

### 真实路径要求

canary 必须使用：

- task-owned disposable real PostgreSQL；
- 显式 runtime/admin 双 DSN；
- 绑定的 30,685 snapshot、migration、fixture 和 expected manifest；
- exact-H Business API；
- exact-H worker/SSE；
- 真实 Qt `MainWindow`；
- 真实 login endpoint；
- `QTest.mouseClick` 触发真实 `cost_summary` home-view button；
- 真实 cold publication；
- 真实 hot navigation；
- 真实第二客户端 runtime snapshot readback；
- 正常 TLS hostname/CA 验证；
- 实际启用并可机械回读的 normal/3Mbps network profile；
- 完整 teardown。

不得用 lower-layer `_v2_request_authoritative_view`、direct service call、mock、SQLite 或预制 payload 替代 Qt button 路径。

### Canary GREEN 的含义

canary 只有在以下全部满足时才称工具/环境 ready：

- CLI control 参数全部被真实入口接收并绑定；
- 两个 profile 都经过真实 TLS 与实际 network route；
- 两个 primary client 都完成真实登录；
- 两个 primary session identity 不同；
- 两个 readback client 都形成独立 session；
- 四个 primary operations 完整、唯一、无丢失；
- cold/hot 分类完整且没有 generic `view_navigation`；
- 两个 profile 均完成 row_count/revision/canonical_hash readback；
- UI 与 readback evidence 可机械比较且一致；
- 零 skip；
- 零 deadline；
- 零丢弃或 missing sample；
- 零残留 Qt/Python thread；
- 零残留 task-owned process；
- 零可见 modal；
- cleanup complete；
- output、stage log 和 dirty-admission bytes/SHA 闭合。

canary 采集的耗时只作为工具诊断信息，不按正式 R1 阈值形成 `PRODUCT_RED`。canary GREEN 只表示：

```text
r1_prequalification_tool_environment_ready = true
formal_R1_started = false
product_verdict = null
```

canary 的四个 operations、readback 和耗时不得进入正式 R1 的 168-operation corpus，也不得与正式 percentile 混合。

## R1E6 — 真实登录、session 与 network-profile 语义

### Primary login

primary client 在调用真实 `/auth/login` 前：

- authenticated token 必须为空或不可用；
- 不得依赖预置 bearer token 通过任何 preflight；
- session ID 必须由当前 fresh session 创建，不能复用旧 session；
- username/password 只从环境读取，不写入 receipt；
- login request 不带旧 Authorization header；
- login response 返回的 access token 才能用于后续 heartbeat、API、SSE 和 Qt runtime；
- login response 的 account/org/project scope 必须与非秘密 control scope 机械一致。

### Fresh session

`fresh session` 的含义固定为：

- 新 client instance；
- 新 session ID；
- 新 login invocation；
- 新 token；
- 独立 lifecycle 和 teardown；
- 不复用前一 session 的 runtime/cache/client object。

`fresh session` 不代表必须使用不同用户账号：

- 同一账号可以建立多个独立 session；
- 不得仅因 account hash 相同而拒绝；
- 可以使用不同账号，但不是准入条件；
- primary 与 readback 可以使用同一账号，但 session ID 和 token 必须独立；
- 所有 formal primary/readback session ID 必须唯一。

### Network shaping

HTTPS CONNECT proxy 只是允许的 shaping implementation 之一，不是唯一实现。

允许的最小 transport kinds 为：

```text
https_connect_proxy
external_network_shaper
```

其中 `external_network_shaper` 可以是 task-owned OS、container 或 loopback route shaper，但必须有明确、可回读的 tool/config identity。

两种实现共享同一 evidence 要求：

- endpoint 仍为真实 HTTPS；
- hostname verification 与显式 CA 验证保持开启；
- `trust_env=false`，禁止无证据继承环境代理；
- profile 名固定为 `normal`、`3Mbps`；
- shaper tool name/version/binary SHA；
- active configuration SHA；
- effective transport kind；
- effective route/transport identity SHA；
- Business/Admin endpoint SHA；
- TLS peer/certificate identity；
- 实际测量的 bandwidth/RTT；
- 3Mbps profile 必须机械证明有效带宽不超过 3 Mbps；
- normal 与 3Mbps 必须分别执行、分别报告；
- 缺少 route、TLS 或 shaper readback 时为工具未就绪。

`https_connect_proxy` 可以继续记录 `proxy_identity_sha256`；`external_network_shaper` 不得被迫伪造 proxy 字段，但必须记录等价的 transport/config identity。不得用 direct unshaped request 冒充 3Mbps。

## R1E7 — 最终冻结与唯一正式 R1 顺序

R1 内部顺序固定为：

1. 机械核验当前 H/tree/P/T、canonical plan、attestation、checkpoint、receipt chain 和唯一 writer。
2. 在允许路径内建立快速 focused RED-capable tests。
3. 实施最小 CLI、collector、login/session、network-profile 和 teardown tooling。
4. 通过真实 CLI 运行最多三次 bounded readiness/canary。
5. 只有真实 CLI 与 canary 全部 GREEN 后，才完成剩余 tracked tooling/test/docs 同步。
6. 运行最终 focused tests；RED 时不得继续。
7. 运行一次 final-tooling cheap static。
8. cheap static GREEN 后形成一个 clean direct-successor T-only commit。
9. 从 post-commit checkout 重新计算 H/tree/P/T。
10. P 必须仍为：

```text
63571feecc46eb21e7fd4aa94e862a49e74b99d6bb738097537369cc18f4b1c1
```

11. 冻结新的 `T@R1_R2`。
12. 将 final changed-path list 与冻结的 R0/R1_R2 required-path set 做 literal intersection。
13. 由于本恢复必然修改 `scripts/phase9_staging_client_performance.py`，而该路径位于冻结 R0 required-path set，R0 intersection 必然非空；因此在最终 T 上完整重验一次且仅一次 R0：
    - exact node `300/300`；
    - signed-GUI module `30/30`；
    - Gate B normal `20/20`；
    - Gate B controlled-load `20/20`；
    - 零 deadline、残留 thread/process、discard/missing。
14. R0 RED 或 tool blocked 时形成 terminal 并停止，不得进入 R1。
15. 只有最终 tuple 的 R0 revalidation GREEN 后，运行一次唯一正式 R1 168-operation qualification。
16. 形成 R1 terminal receipt/checkpoint 后停止；不得进入 R2。

禁止在 readiness GREEN 前：

- 运行 final-tooling cheap static；
- 形成最终 tooling commit；
- 冻结 `T@R1_R2`；
- 启动昂贵 R0 revalidation；
- 启动正式 R1。

禁止在 `T@R1_R2` 冻结后发生任何 tracked change。若发生，当前 tuple 关闭，必须重新执行本顺序，不得继续正式 R1。

### formal_R1_started

`formal_R1_started=true` 只能在以下条件全部满足后记录：

- clean final H/tree；
- P 和 `T@R1_R2` 已冻结；
- plan/checkpoint/P/T control binding 全部通过；
- required-path intersection 已裁决；
- R0 revalidation GREEN；
- disposable PostgreSQL、双 DSN、API、worker/SSE、Qt、TLS、network profiles 和 session matrix preflight 全部 ready；
- runner 即将开始最终冻结 tuple 的第一个正式 primary operation。

runner 必须在第一项正式 operation 开始前原子记录：

```text
formal_R1_started = true
formal_primary_operation_target = 168
```

以下活动必须保持：

```text
formal_R1_started = false
```

- parser/focused tests；
- dirty readiness；
- 四操作 canary；
- cheap static；
- commit/T freeze；
- R0 revalidation；
- 任何正式矩阵开始前的 preflight failure。

正式 invocation 开始后发生工具失败时，terminal receipt 必须保留 `formal_R1_started=true` 并关闭该 tuple；不得在同一 tuple 运行第二次 formal R1。

## R1E8 — 正式 R1 合同完整保留

唯一正式 R1 不得减少原有任何要求：

- task-owned disposable real PostgreSQL；
- runtime/admin 显式双 DSN；
- runtime role 非特权、admin role 具备所需管理能力；
- 30,685 snapshot；
- migration、fixture、expected-view manifest binding；
- exact-H Business API；
- exact-H worker/SSE；
- 真实 Qt client；
- 真实 login；
- 登录后的真实 home-view button 路径；
- `normal`、`3Mbps` 两个 profile；
- 每个 profile 3 个 fresh primary sessions；
- 14 个 canonical views；
- 每个 view cold/hot；
- 恰好 168 个 primary operations；
- 每个 profile/session/view 的第二客户端 row_count/revision/canonical_hash 一致性；
- startup、login、main_interactive 独立采集；
- cold：
  - `direct_user_operation`
  - `cold_async_publication`
  - cold end-to-end
- hot：
  - `direct_user_operation`
  - hot end-to-end
- generic `view_navigation` 零出现；
- profile 指标分别计算；
- 同时输出 overall；
- overall 不得掩盖 profile RED；
- 零 skip、deadline、discard、missing、residual thread/process、visible modal；
- cleanup complete；
- 不允许 full recompute、hidden fallback、SQLite authority 或 silent stale-row no-op。

正式产品阈值保持：

```text
direct feedback max <= 150 ms

cold event loop:
p95 <= 50 ms
p99 <= 150 ms
max <= 500 ms

cold end-to-end:
p95 <= 3 s
max <= 5 s

hot end-to-end:
p95 <= 1 s
```

正式 verdict 保持：

- 工具、环境、分类、identity、collector、session、TLS、DSN、process、teardown 或 evidence 不完整：`CERTIFICATION_TOOL_BLOCKED`；
- 工具资格有效且产品阈值、数据一致性或业务不变量失败：`PRODUCT_RED`；
- 全部要求满足：`R1_PRODUCT_QUALIFICATION_GREEN`。

readiness/canary 的观察不得覆盖或预判该正式 verdict。

## R1E9 — Plan/attestation control change 的身份影响

本 errata 若在用户另行批准后落盘，只允许以单独的 control-only change 修改：

```text
docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md
docs/plans/COSTFLOW_2_2_2_PLAN_ATTESTATION.md
```

影响固定为：

- H 改变；
- tree 改变；
- canonical plan bytes/SHA 改变；
- attestation bytes/SHA 及 embedded plan SHA 改变；
- 全局 T 改变；
- P 必须逐路径、bytes、SHA 和 identity 完全不变；
- 当前 `T@R1_R2=f0723041...08d` 成为历史 predecessor identity，不能作为后续正式 R1/R2 的最终 T。

不得把 plan/attestation control commit 与 runner tooling commit 合并。

### Required-path impact

冻结 required-path set 保持原字节、原顺序、原 hash，不得回写：

```text
R0:
count = 19
canonical_sorted_json_sha256 =
dc174ee4e16b727e015e4ba5f68c02ab49b84fb46a4db5cb7b93cfa27c954844

R1_R2:
count = 109
canonical_sorted_json_sha256 =
1c8165bdc3b30265ea8be918f5d7af706a6bee78d2ec08372e7f98cb77e848e6
```

canonical plan 与 attestation 已属于 E3 全局 control required paths，且位于冻结 R0/R1_R2 required-path set。因此 control-only changed paths 与 R0、R1_R2 的 intersection 均非空。

裁决为：

- 旧 R0/R1 evidence 继续保留为不可变历史证据；
- 不在 control commit 后立即重复昂贵资格；
- 等 runner tooling、真实 canary、cheap static 和最终 T freeze 全部完成后，在最终 tuple 上统一重验一次 R0；
- R0 GREEN 后运行唯一正式 R1；
- 不得把 plan control change 当作重开 Phase 2–6 的理由。

### Phase 2–6

只要 P equality 成立：

- Phase 2–6 保持冻结；
- 不重跑 producer；
- 不生成 compatibility receipt；
- 不重新调查 Oracle/inventory；
- 不改写历史 source archive；
- T-only control/tooling changes 不得重开 Phase 2–6。

若 P 发生任何变化，立即停止，按既有 P 变化矩阵处理；本 errata 不授权 P change。

### Successor checkpoint chain

`checkpoint-0016.json` 保持原地、原字节、原 SHA 不变。

若 control errata 获批落盘，新的 immutable successor checkpoint 必须：

- 直接 `supersedes` checkpoint-0016；
- 保留原 `root_predecessor`；
- 绑定 post-control-commit H/tree/P/T；
- 绑定 plan path/bytes/SHA；
- 绑定 attestation path/bytes/SHA；
- 绑定 attestation embedded plan SHA；
- 满足三方 plan SHA equality；
- 绑定 changed paths 和 R0/R1_R2 intersection；
- `state=CERTIFICATION_TOOL_BLOCKED`；
- `reason=R1_EXECUTION_ORDER_SUPERSESSION_RECORDED`；
- `formal_R1_started=false`；
- `production_started=false`；
- `only_allowed_next_action=STOP_AWAIT_R1_EXECUTABILITY_RECOVERY_AUTHORIZATION`。

后续顺序为：

```text
checkpoint-0016
→ control-only successor checkpoint
→ final-tooling/T@R1_R2-freeze checkpoint
→ R0 revalidation terminal checkpoint
→ R1 terminal checkpoint
```

readiness attempt 本身只生成仓库外、不覆盖的 diagnostic output/stage log/admission manifest，不为每次非 terminal attempt 创建 release-stage checkpoint。若三次预算耗尽，则创建一个不可变 `CERTIFICATION_TOOL_BLOCKED` terminal checkpoint。

任何 checkpoint 不得覆盖原 checkpoint 或原 receipt。

## R1E10 — 失败恢复和 stop 条件

| 失败位置 | 允许恢复 | 必须停止 |
|---|---|---|
| Control landing identity | 只读复核一次 | H/tree/P、plan/attestation 三方 SHA、clean/detached 或 predecessor 不一致 |
| Focused RED loop | 仅在允许的既有 runner/test/docs 中修复 | 需要新增文件、框架、产品路径或 P change |
| Readiness CLI | 在三次总预算内修复 CLI/control/collector 接线 | monkeypatch/internal-call 结果不得算 readiness |
| Real PostgreSQL/DSN | 修复 task-owned disposable environment | SQLite/mock/production DB、缺双 DSN、secret 泄露 |
| Login/session | 修复真实 login/session 接线 | primary 依赖预置 token、复用 session、跳过 login |
| Network profile | 修复真实 TLS/shaper/route evidence | 无真实 shaping、TLS identity 不明、把 CONNECT 当唯一实现 |
| Canary | 在剩余 attempt 内修复工具/环境 | 不得形成 PRODUCT_RED 或 R1 GREEN；第三次失败后 CTB |
| Cheap static | 修复仍在允许 tracked scope 内的 T | canary 未 GREEN 前不得运行；P change 立即停止 |
| Final tooling commit | 重新读取 identity | 非 direct successor、dirty、P 不同或 changed path 越界 |
| Required-path intersection | literal set intersection | 无法分类时 `STOP_UNCLASSIFIED_T_IMPACT` |
| R0 revalidation | 一次正式 revalidation | RED/tool blocked 后不得进入 R1，不得重复昂贵 R0 |
| Formal R1 preflight | 保存 CTB evidence | `formal_R1_started=false`，不得宣称产品 verdict |
| Formal R1 after first operation | 保存完整 terminal evidence并关闭 tuple | 同 tuple 不得第二次正式 R1 |
| Formal product breach | 保存 `PRODUCT_RED` | 不得进入 R2，不得用 canary/重跑覆盖 |
| R1 GREEN | 形成 immutable terminal checkpoint | 未获用户授权不得进入 R2 |

任何环节不得启动 R2 restore/performance、formal composite、source archive、R3 package、R4 deployment 或生产操作。

## R1E11 — 精确 supersession matrix

`复用`表示原条款继续生效；`修改`只替换明确冲突部分；`废止`只取消未来控制力，不删除历史文本或 receipt。

| 原条款/现有实现 | 处理 | 新控制规则 |
|---|---|---|
| `Cheap static 与最终 T 冻结`：R1 tooling 完成后直接 final-tooling cheap static/freeze | 修改 | 在 R1 recovery 中，先完成最多三次真实 CLI dirty-readiness 和四操作 canary；只有 canary GREEN 后才允许一次 cheap static、clean T-only commit 和最终 `T@R1_R2` freeze |
| R1 入口：`R0 GREEN；相同最终 P/T；cheap-static receipt 仍有效` | 修改 | 拆分为内部 recovery entry 与 formal entry：recovery 可从 checkpoint-0016 的 tool-blocked 状态进入 readiness；formal R1 仍要求最终 clean tuple、cheap static、冻结 T、required-path 裁决和该 tuple 上 R0 revalidation GREEN |
| 第 7 节“R1 工具/环境失败”：`修复受影响 T/DSN/collector；重新 cheap static、冻结 T、从 R0 资格开始` | 细化 | 该条款明确授权在 cheap static/T freeze/R0 前运行最多三次 exact-dirty、真实 CLI readiness；只修 CLI、collector、DSN、auth、service、session、network-profile、teardown |
| `PRODUCT_QUALIFICATION_TOOLING` 最小重验 | 修改并保留核心 | tooling 仍须 cheap static、新 T、R0/R1；但昂贵 R0 不再作为开发循环，只在 canary GREEN、最终 tooling commit 和 `T@R1_R2` freeze 后重验一次 |
| E3 `R0→R1_R2` required-path intersection | 复用并精确应用 | 最终 changed paths 包含 R0 required path 中的 R1 runner，因此 R0 intersection 非空；最终 tuple 必须完整重验一次 R0 |
| `R0-Qualify 开始后 tracked T 变化关闭 tuple` | 复用 | readiness dirty changes 全部发生在 freeze 前；最终 T freeze 后禁止 tracked change |
| `R1 最终资格后至 formal composite 之间 T 不变` | 复用 | 正式 R1 开始后 `T@R1_R2` 完全不变；R1 GREEN 后继续锁定到 formal composite |
| 现有 runner 只在 parser monkeypatch test 中证明 dispatch | 废止其资格证明能力 | focused test 可保留隔离测试，但 readiness 必须经真实 subprocess CLI；monkeypatch parser/internal collector 不构成 readiness |
| 现有 runner 缺 `--canonical-plan/--checkpoint/--p-manifest/--t-manifest` CLI 参数 | 修改 | 参数必须由真实 argparse 公开接收并进入 control binding |
| 现有 runner 强制 HTTPS CONNECT proxy | 修改 | CONNECT 只是允许实现之一；也允许有机械 tool/config/route evidence 的 external shaper，真实 TLS 和 profile 证明不降低 |
| 现有 runner 在 primary login 前要求预置 authenticated token | 废止 | primary token 必须由当前真实 login 返回；登录前 token 不可用 |
| 把 fresh sessions 解释为不同用户账号 | 废止 | fresh 只要求独立 login/client/session/token/lifecycle；同一账号允许建立多个唯一 session |
| 正式 R1 real PostgreSQL、双 DSN、API、worker/SSE、Qt | 复用 | 原要求全部保留 |
| 正式 R1 normal/3Mbps、3 sessions/profile、14 views cold/hot、168 operations | 复用 | 不减少、不以 canary 样本替代 |
| 正式 R1 第二客户端一致性、分类、profile/overall、全部阈值 | 复用 | 不减少；canary 不进入正式分布 |
| `PRODUCT_RED` / `CERTIFICATION_TOOL_BLOCKED` / `R1 GREEN` 定义 | 复用并明确边界 | readiness 只能证明工具 ready 或最终形成 CTB；只有正式 168-operation qualification 可形成产品 RED 或 R1 GREEN |
| `formal_R1_started` 旧记录时点不明确 | 修改 | 仅在最终冻结 tuple 的第一个正式 primary operation 即将开始时原子写 true；所有 readiness、canary、static、R0 均为 false |
| checkpoint-0016 与两份 R1 CTB receipts | 复用为不可变历史 | 新 checkpoint 只能通过 supersedes 引用；不得覆盖、删除或改写 |
| Plan/attestation 属于全局 control required paths | 复用 | 落盘会改变 H/tree/T并命中 R0/R1_R2；P 必须不变，最终 T 后统一重验 R0/R1 |
| Phase 2–6 冻结边界 | 完全复用 | T-only control/tooling change 不得重开 Phase 2–6 |
| R2–R4 边界 | 完全复用 | 本 errata 不授权或提前进入任何后续阶段 |

## R1E12 — 推荐落盘与后续执行顺序

### A. Control errata 落盘窗口

仅在用户另行明确授权后：

1. 重新核验当前 H/tree/P、clean/detached、checkpoint-0016 bytes/SHA 和唯一 writer。
2. 以 UTF-8 安全编辑，只在 canonical plan 末尾完整追加本 `R1 EXECUTION ORDER ERRATA`；不得改写前文。
3. 同步 attestation，使其 embedded plan SHA 指向新的实际 canonical plan SHA。
4. 只运行获批的 encoding guard；不得运行 R0、R1、pytest、cheap static 或 gate。
5. 证明 tracked diff 恰好只有 canonical plan 与 attestation。
6. 使用现有 P/T v3 证明 P 逐路径、bytes、SHA、identity 不变。
7. 形成一个 clean direct-successor control-only T commit。
8. 从 post-commit checkout 重新计算 H/tree/P/T。
9. 创建绑定 post-commit plan/attestation/H/tree/P/T、required-path intersections 和 checkpoint-0016 predecessor 的 immutable successor checkpoint。
10. 停止并等待单独的 R1 executability-recovery 授权。

### B. R1 executability-recovery 窗口

仅在用户随后明确授权后，由一个 fresh、packet-only、无 nested writer 的 R1 TASK：

1. 机械核验 control successor checkpoint 和唯一 writer。
2. 只在 R1E3 的允许路径中工作。
3. 建立 focused RED-capable tests。
4. 实施最小 runner 接线。
5. 运行最多三次真实 CLI readiness/canary。
6. canary GREEN 后完成 tooling/test/docs。
7. 运行最终 focused tests。
8. 运行一次 cheap static。
9. 形成 clean direct-successor T-only commit。
10. 重新计算 H/tree/P/T，证明 P 不变。
11. 冻结 `T@R1_R2`。
12. 记录 changed paths 和 required-path intersections。
13. 完整重验一次 R0。
14. R0 GREEN 后运行一次正式 R1 168-operation qualification。
15. 创建实际 terminal receipt 和 immutable checkpoint。
16. 停止；不得自动进入 R2。

### C. Controller 独立裁决

TASK 结束后，Remaining Release Controller 必须独立读取并重哈希：

- actual H/tree/P/T；
- clean/detached；
- plan/attestation identity；
- final changed-path list；
- R0/R1_R2 required-path set descriptors；
- literal intersections；
- cheap-static receipt；
- R0 revalidation receipt；
- R1 terminal receipt；
- checkpoint predecessor/supersedes chain；
- `formal_R1_started`；
- terminal verdict。

只有机械核验为 `R1_PRODUCT_QUALIFICATION_GREEN` 后，Controller 才可提出下一份 R2 Freeze/Restore/Performance authorization packet；未获用户明确批准前继续只读等待。

# R1 CONTINUOUS EXECUTION AUTHORITY

1. checkpoint-0018 及其三个 dirty paths 是唯一恢复起点，禁止 reset、重建或丢弃。
2. formal_R1_started=false 时属于工具工程循环；preflight、matrix 前失败及 primary_operations=0 不计正式或固定次数预算。
3. 只要 changed paths 仍在 R1E3 范围、P 不变且每轮出现新的机械进展，同一个 R1 TASK 必须继续修复和验证，不得返回 Controller。
4. 只有相同 bytes/environment 下同一根签名连续三次、越界、P 变化、writer/identity 冲突或安全风险才停止。
5. 相同候选真实四操作 canary 连续 2/2 GREEN 后，依次执行 cheap static、tooling commit、T freeze、一次 R0 revalidation、一次正式 R1。
6. focused GREEN、canary、commit、T freeze 和 R0 GREEN 都不是暂停点。
7. R1 terminal 后停止；本节不授权 R2。
8. 本节覆盖 R1E4 的 maximum_readiness_attempts=3 和 STOP_R1_READINESS_BUDGET_EXHAUSTED。

授权语义：本 authority 已由用户正式批准；从 checkpoint-0018 的现有 dirty diff 连续执行 R1 至 terminal；禁止 reset、丢弃补丁或进入 R2。
