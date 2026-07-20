# CostFlow 2.2.2 最终全量上云主计划（唯一基线，Phase 0–9）

## 文档治理

本计划完整替代此前版本，并永久保留 Phase 0–9 骨架。后续修订只能：

1. 指明受影响的 `Phase N`；
2. 在决策台账增加“保留、修订或拒绝”及理由；
3. 修改对应阶段的具体条目；
4. 不得压缩成新的摘要计划，不得丢失停止条件、证据合同或发布链；
5. 不得读取旧任务重新构建历史，不得搜索 superseded H/runs；
6. 已由本计划、后续明确批准或本计划指定的 exact 2.1.27/2.2.0 证据唯一决定的事项，不得因实现、测试或叙述文档漂移重新询问；这些冲突必须作为实现偏差修复。只有上述权威均不能唯一决定、且会改变业务身份、金额、覆盖、权限、退休或生产发布行为的新事实，才允许一次性汇总询问。

计划状态：

- Phase 0 已完成，不得重跑；
- Phase 1 已完成，不得重新裁决；
- 当前唯一下一阶段是 Phase 2 的单一 dirty 根因与实现批次；
- 当前 dirty Gate 仅为稳定性诊断，不是正式发布证据。

## 固定执行边界

- 唯一 worktree：`C:\tmp\CostFlow-parity-53377312`
- 当前 HEAD：`dbfb03e875f38b5d9d9e514a8f41f212db2d3ec0`
- 当前 tree：`f94359b49a50edb543d3138a7011c5338751765c`
- detached、dirty，初始仅有：

  - `scripts/phase9_semantic_parity_cloud_adapter.py`
  - `tests/test_semantic_parity_actual_producers.py`

- 初始 diff：2 files，162 insertions，13 deletions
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
| 其他计算和功能 | 以正式 2.2.0 的成熟用户行为为默认基线 |
| 2.2.0 版本 | tag `v2.2.0-phase9` → commit `265c93fef12035a72bce302b5893c74e7985a879`，tree `bf7be04e6233a6638cdacbd2206dafef0a1e9759` |
| 2.2.0 财务路径 | 使用成熟桌面 P1 单一口径，不采用同 commit 中迁移期“已发生=已付款”的云读模型 |
| 后续批准 | 有可追溯证据的后续明确批准优先于旧版本默认值 |
| 名称与编号 | 名称/地址是业务权威；项目号、供应商号只展示；内部继续使用稳定 UUID |
| 剩余未付款 | `max(动态成本 - 已付款, 0)` |
| 功能清单 | 2.2.0 真实用户功能为底线，保留有证据的后续新增；未批准缺失一律 RED |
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
```

每个正式 evidence 必须直接携带并交叉验证这些字段，不允许 wrapper 补贴或人工重贴。

# Phase 0 — Handoff 与 standalone Gate（已完成，不得重跑）

## 已完成身份门

- HEAD/tree/detached/dirty 文件集合与既定 handoff 一致；
- diff 原始 SHA 与 Git blob SHA 已分别记录；
- 未 restore、stash、commit、reset、clean 或修改初始 dirty diff。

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
- PostgreSQL 唯一共享权威；
- revision、幂等、audit、SSE、job 和验证缓存；
- “不计入动态成本”的主行及付款子记录可查询，但不得进入任何财务汇总；
- 有独立不变量证明的历史 bug 修复。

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

从 2.2.0 tag 的代码、`DEVELOPMENT`、feature map、Qt entry code 和测试建立
reference-only inventory：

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

方向唯一才进入 Phase 2；任何会改变身份、覆盖、权限、金额或退休规则的歧义必须
fail-closed 询问用户。

# Phase 2 — 单一 dirty 实现批次

## 目标

在当前 dirty batch 一次完成：

- 组合 Oracle；
- Gate/PRODUCT/FULL-CLOUD 证据合同；
- Ramp 两 form 身份和人工保护；
- PostgreSQL 唯一权威；
- 性能、质量、签名、部署和发布入口已知缺口。

不得等到 terminal、性能或签名阶段再补已知 runner 缺口。

Phase 2 和 Phase 3 commit 前必须尽可能一次性完成所有可发现根因、focused/static/mock/loopback preflight 和真实 Ramp staging；期间不得 stage、commit、生成 release source archive 或安装包。

focused/static/mock/loopback checks 只作为低成本实现反馈，不形成正式 evidence、H 或中间包；不得发现一个问题便创建一个 H。

## A. 组合 Oracle 与 BUSINESS Gate

扩展现有 semantic evidence 入口，不新建平行 runner：

- 2.1.27 只生成冻结识别结果；
- 冻结识别交给 exact 2.2.0 P1 拆分、合同、财务、lifecycle、AI 和视图逻辑；
- approved 2.2.2 override 最后应用；
- 每条规则记录完整 Oracle profile、base 和 override 顺序；
- 14 视图按字段来源组合，不能让一个 legacy adapter 代表全部规则；
- 实际 14-view 走 shipping `/runtime/snapshots/manifest` →
  `/runtime/snapshots`，重新计算 payload hash，记录真实 detail/footer/summary/
  widget/revision/hash；
- actual canonical surface 必须由 Gate/evidence validator 从原始 rows、
  presentation、financial contract 和 manifest binding 独立重建；不得信任 producer
  自报的 bridge hash；
- Gate 同时硬校验 composite Oracle-normalized views 和 actual canonical
  surface；synthetic PG/oracle rows 只可作诊断，不能替代实际用户界面值；
- `payment`、`metrics` 必须绑定各自完整 native runtime rows；
  `project_budget`、`cost_report` 必须绑定各自完整 widget payload；四者均不得
  复制 `cost_summary`；
- 每个 ViewMode 的稳定记录身份和所需金额/correctness 字段必须完整；缺字段、
  重复/缺失 identity、结构错误或所需 row/widget 对账失败均进入 `uncovered`
  并技术 RED，禁止补零；
- Legacy 与 Cloud 的业务 surface 相等即可；不要求两个体系的 revision 数字相同，
  但 Cloud manifest/snapshot/双客户端 revision/hash 必须严格一致；
- content hash 必须由 Gate 对 detail+footer+summary 重新计算；
- uncovered、首项退出或部分读取均为技术 RED。

正式 runner：

- source count 固定 24,295 / 2,770 / 3,620 / 30,685；
- `--source-archive` 为真实文件，runner 自己计算 SHA；
- checkout HEAD/tree 必须等于 binding；
- 输出路径必须不存在；
- formal Cloud 必须包含 disposable PostgreSQL binding。

## B. Ramp parser、身份与 reconciliation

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
   token、plan hash、人工影响和逐叶金额计划；用户第二次看到并确认该 refreshed
   preview 前不得写入；
8. 未解决或仍绑定旧 preview 的请求不得 confirm；
9. 新记录只分配新的最大 occurrence；
10. retired occurrence 不得给无关新行复用。

完整相同重传可生成 attempt/receipt/audit，但不得新增 source row、业务 revision、
projection 或 job，也不得改变 canonical snapshot hash。

## C. 人工修改、金额变化与退休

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

Preview 必须逐项展示 retire rows 和 `manual_overlay_impacts`。用户对完整 preview 的一次 confirm 即授权执行其中列明的同-form retirement；不再新增或等待第二套逐行 retire-only UI。若 preview 未完整展示人工影响，属于实现 RED，不得重新询问业务规则。

## D. UI 与导入帮助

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

## E. PostgreSQL 唯一共享业务权威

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

## F. PRODUCT 与 FULL-CLOUD runner

PRODUCT：

- 逐 operation 双版本 Oracle；
- 2.2.0 inventory 只读静态；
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

## G. 性能、质量、签名与发布入口预修

- acceptance 入口 fan-in projection/server、Qt client、production/2x plans、
  PRODUCT operation×规模×网络；
- 更新所有 30,141 常量为 30,685；
- split 数量绑定 Phase 4 实际 count/hash；
- pre-freeze 绑定 BUSINESS/PRODUCT/FULL-CLOUD/snapshot/migration/runtime；
- Linux collector 重哈希 scenario 和 Gate，并校验其中嵌入的 producer descriptors；
- Windows acceptance 独立重开/重哈希全部 producer 输入；
- `check.ps1` 支持 repo 外 JUnit/evidence；
- 所有正式 JSON 收据为无 BOM UTF-8，Windows PowerShell 5.1 写入路径必须被负测；
- performance/query-plan 入口验证 clean exact checkout，不只比较 HEAD/tree；
- application restore 必须绑定外层 dump/image/container/cleanup receipt；expected
  capture 绑定当前 H/30,685 candidate dump，不得锁死历史 dump SHA；
- Build 强制 no-cache、全新目录、禁止 `SkipBuild`；
- Build 开始前即强制三 terminal、restore、performance、full gate 全部同 H；
- signed GUI 记录 PID、映像路径/hash、Authenticode 和 signed manifest，并输出
  Phase 8 全部高风险 GUI check 的机器矩阵；
- application restore 的 expected business table set 必须由 migration 042 和 expected manifest 机械生成并重哈希，不得硬编码表数量；
- Full Setup 必须作为最终 2.2.2 必需资产进入 signed build、prepared、terminal binding，并具有独立 fresh-install/start/login 负测和正式验收；
- production apply 的首个写操作前必须验证真实 backup receipt；部署必须实际应用并回读 migration ledger/schema identity；
- main/tag/GitHub Release 入口必须支持中断后的同 identity 只读回读续跑；不一致时 fail-closed；
- Phase 8 signed GUI 只验本次本地签名资产，禁止在 feed-last 前读取生产 COS feed，
  禁止把硬编码版本或旧 feed HTTP 200 当作探测结果；
- evaluator 同时要求 BUSINESS、candidate_behavior、FULL-CLOUD、
  current_source_performance、signed build、actual image、signed_gui_acceptance。

发布入口只做 mock/loopback focused 测试，不访问生产：

- deploy 支持真实 build/restart/readback，dry-run 默认零生产 I/O；
- smoke 覆盖 Auth/Business/Admin/AI、真实登录、权限、diagnostics 和 lockout；任何
  skip/缺凭据均不得生成 formal ready=true，RED 非零退出；
- 8443 支持 snapshot/close/reopen/readback，并把完整 provider sequence、中间
  reopened readback/探针和最终 closed readback/探针绑定到 GREEN evidence；
- main ff-only、annotated tag、GitHub Release/readback；
- `release.ps1 Terminal` 必须传 GitHub Release evidence。

## H. Focused tests 与文档

只运行受影响 focused tests、必要静态检查和文档生成；不得运行正式完整门、正式性能、
正式 terminal、正式构建或生产动作。

覆盖 parser/header、Link、三 hash、global occurrence、并发锁、multiset、重传、
form retirement、amount-only、歧义、overlay 恢复、Qt→API→PG、组合 Oracle、
PRODUCT、FULL-CLOUD、性能 fan-in、no-cache、signed image、deploy/smoke/release 负测。

还必须覆盖 confirmed complete-form retirement 和 `manual_overlay_impacts`、固定
legacy 3,075/25/1/0 绑定、exact 2.2.0 三角色权限、动态 restore table manifest、
Full Setup required/fresh-install、production backup/migration readback，以及
same-identity release resume。

代码完成后一次运行 `python scripts/gen_docs.py`，同步 T1–T7 触发的 narrative docs；
修正任何把 confirmed-preview retirement 写成“仍等待批准的 retire-only UI”的叙述；
这是文档漂移，不是新的业务停止条件。不修改 frozen transformer，不把逻辑放入
`CostFlow.py`。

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

## 执行

只用本机一次性 Docker PostgreSQL；不连接腾讯云；一次应用 migration 042；使用真实
Qt 用户入口；repo 外全新 evidence 目录。

执行任何 confirm 前，必须按固定旧 snapshot 和两份 CSV 的完整 SHA-256 重新机械验证上述 3,075/25/1/0 绑定；任一 hash、计数或人工状态不符即 fail-closed，不猜测 form 归属。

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
7. 后续所有正式 evidence 复用同一 H、同一 tree、同一 snapshot 和同一 source archive；
8. 进入 Phase 4。

正常绿色路径中，Phase 3 之后不得因阶段名称变化创建、amend 或替换 commit，也不得重新生成 source archive。

若 Phase 3 RED，仍在同一 dirty batch 中一次性收口根因；不得先提交再修。

# Phase 4 — 同一 H、同一 snapshot 的正式 BUSINESS terminal

## Phase 4–6 共同执行规则

在共同输入和环境 binding 有效时，Phase 4–6 各 collector 必须完整读取、不首项退出，并在该 terminal tranche 结束后一次性汇总共同根因。不得发现一项便修改 H 再运行下一项。

只有仍具有有效前置条件的检查才继续执行；若共同 snapshot、source archive、database 或 release binding 已失效，不运行依赖它们的 downstream collector，不制造无效 evidence。

现有 semantic runner 显式接收 active source、parent amounts、source archive、
2.1.27 recognition root、2.2.0 calculation root、Oracle profile、operation inputs、
runtime scope、disposable PG DSN env、commit/tree/archive/migration/snapshot/runtime
binding 和四个全新输出。

一次生成 scenario、composite reference、cloud evidence、Gate。不得复用 Phase 0，
不得重跑旧客户端。

必须验证三类识别、2.2.0 split/金额/舍入/人工优先、合同/付款/供应商/项目/成本码、
退款/无合同/承诺、动态排除、守恒、删除恢复/revision/idempotency、AI writeback、
14-view actual+normalized detail/footer/summary/revision/hash、跨视图财务、PostgreSQL
binding、release binding、uncovered=0。

正式未批准差异为零；批准变化/已修 bug 必须 profile 明示。RED 时完整读完所有
evidence，按共同根因输出，并继续完成 Phase 4–6 中所有仍具有效前置条件的签前诊断；
不得在 Phase 4、5、6 之间逐项修改 H。若需 tracked code 修改，在该 terminal tranche
完成统一 fan-in 后回 Phase 2；修复后形成一个替代 exact H，并重新经历 Phase 3–4；
旧 BUSINESS evidence 失效。

# Phase 5 — 同一 H 的 PRODUCT behavior terminal

参考：

- 功能：2.2.0 tag；
- 三类识别：2.1.27；
- 后续新增/批准：决策台账；
- 不运行、修改、打包或测量旧客户端。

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
```

输出为签前 `candidate_behavior`，不要求 signed asset，不冒充 Phase 8。

# Phase 6 — 同一 H 的 FULL-CLOUD authority terminal

prepare 从 shipping registry 机械生成 63 mutations、10 jobs、11 imports、14 views、
A/B/denied 账号、loopback API、disposable PG、source archive、Ramp receipts、
snapshot 和完整 binding；不得手填通过。

63/63：真实 PG 写入、权限、OCC、idempotency、revision、audit/event、readback、
零本地写。

10/10：enqueue、lease、progress、retry、dead-letter、cancel、output revision/hash、
不重复。

11/11：真实 Qt→server parser→preview→confirm→PG→job→第二客户端；Ramp 绑定
Phase 3 两 form receipt。

14/14：相同 scope/revision，actual detail/footer/summary/hash、成本非空、财务一致、
双客户端 SSE、未验证缓存不展示。

零本地权威：shipping reachability、SQLite read/write/fallback=0、
SyncEngine/sync_queue=0、allowlist 字段证据、本地业务计算=0。

正式输出必须写入此前不存在的全新 repo 外目录；目录已存在即技术 RED，禁止覆盖。
输出必须同时包含每个 section 的 machine artifact 和最终 terminal manifest。

Phase 4–6 全 GREEN 后才称 `parity candidate H`。

`parity candidate H` 是 Phase 3 同一 exact H 的验收状态，不创建新 commit、tree、
source archive 或安装包。

# Phase 7 — 应用恢复、候选审计、正式性能与 release-final H

## A. 应用级恢复

一次性本机 PG 恢复绑定备份，按 migration 042 和 expected manifest 动态生成并验证
全部 CostFlow 业务表，不得硬编码 `43`；验证 migration 042、
rollback/reapply、roles/RLS/ACL、UUID/MFA 关联（不输出秘密）、30,685 snapshot、
计数/hash 和生产回滚步骤（不连接生产）。

保留 `costflow_business LOGIN`，证明 NOSUPERUSER、NOCREATEDB、NOCREATEROLE、
NOREPLICATION、NOBYPASSRLS。完整 Supabase 裸机 DR 发版后独立执行。

## B. 候选机器审计

绑定 BUSINESS、candidate_behavior、FULL-CLOUD、H/tree/archive、migration 042、
snapshot、fixture/runtime、restore、Phase 4 实际派生 split inventory count/hash 和
性能精确排程，拒绝旧 H/snapshot/evidence。

## C. 正式性能

同一 H/archive/snapshot/fixture/disposable PG，一次 fan-in：

1. PostgreSQL projection/server；
2. 真实 Qt client；
3. production/2x query plans；
4. PRODUCT 全 operation × production/2x × normal/weak；
5. 统一 evaluator。

性能 collector 必须从 Phase 4 BUSINESS binding 读取并重哈希同一派生 split
inventory count/hash，再与当前 disposable PG 动态读取结果比较；仅在性能时重新数一份
未绑定 inventory 不构成同源证据。

Linux collectors 重哈希 scenario 和 Gate，并校验其中嵌入的 producer descriptors；
Windows host acceptance 独立重开并重哈希全部 producer 输入。

覆盖启动、登录、视图、筛选、搜索、排序、mutation pending→confirm→repaint、
SSE/第二客户端、jobs、3Mbps/150ms、gzip、event-loop、HTTP 次数/字节、query/pool、
no full recompute、no N+1、set-based/COPY、count/revision/hash parity。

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

性能 RED 且需 tracked code 修改时，先收齐所有性能共同根因，并继续完成仍具有效
前置条件的签前诊断，统一汇总 BUSINESS、PRODUCT、FULL-CLOUD、恢复和性能全部可获得
根因；随后回 Phase 2 一次修复，形成一个替代 exact H 并重新执行其正式 evidence
chain。三 terminal、恢复和性能全部重绑，不得沿用旧 evidence，也不得一个失败点创建
一个 H。

性能 GREEN 后，将 Phase 3 的同一 exact H 标记为 `release-final H`。这只是同一
commit 的状态升级，commit/tree/source archive 均不变，不产生中间包。

# Phase 8 — release-final H 的唯一完整门、签名构建和签名字节验收

Phase 8 前不得生成可发布或可签名的 2.2.2 中间安装包。

## A. 唯一完整质量门

一次运行 `powershell -File scripts/check.ps1`：compile、无 maxfail、8 worker 的完整 pytest、
JUnit、ruff、`gen_docs.py --check`、docs/symbols、release binding。收据含命令、
exit、stdout/JUnit SHA、H/tree/archive/snapshot/migration/runtime、clean tree。

任何 RED 若需代码修改，release-final 状态失效；必须先收齐完整质量门全部失败，再回
Phase 2/3 一次性修复，不得逐项创建 H。

## B. 唯一无缓存签名构建

这是整个计划第一次也是唯一一次计划成功的安装包构建。

全新 build/dist/release，禁止 `SkipBuild`、禁止旧 2.2.2 asset；只读旧包可生成合法
delta。通过一次 build invocation 生成 executable、portable、setup/full setup；
Full Setup 不是可选资产，缺失即构建 RED；验证全部 Authenticode，生成一个不可变
signed release asset set 和 signed manifest，绑定 release-final identity、三 terminal、
restore、performance、full gate、signer 和每项 size/SHA。不得为不同验收阶段分别构建
setup、portable 或 full setup。

Build 入口本身必须在开始构建前验证三 terminal、restore、current_source_performance
和唯一 full-gate 收据；缺一项即零构建技术 RED。signed build manifest 必须直接保存并
重哈希这些输入，不能等 PrepareAndPromote 时才外层补齐。

## C. 签名字节 GUI

实际安装并启动签名程序，记录 PID、绝对进程映像、映像 SHA、Authenticode、
signed manifest 对应关系、安装/启动收据。Windows host 重新打开并重哈希全部正式
producer inputs。

覆盖安装/启动/单实例/最小化恢复、登录、14 视图、菜单/工具栏/右键、搜索/筛选/
排序、编辑/删除/恢复、Link/复制、11 imports/exports、两 Ramp preview、中英文、
revision/hash/SSE、错误/diagnostics 和轻量性能，以及 Full Setup 独立全新安装、启动、
登录和签名验证。轻量性能不替代 Phase 7。

## D. 最终 evaluator

同一 release-final identity 必须同时有 BUSINESS、candidate_behavior、FULL-CLOUD、
restore、current_source_performance、quality、signed build、actual image、
signed_gui_acceptance。任一 identity/hash/count/evidence 缺失即 RED。

# Phase 9 — 生产部署、8443、feed-last、main/tag/GitHub Release 与 terminal

只有 Phase 8 全 GREEN 才允许生产。

## 1. 备份与部署

保存生产 DB、服务源码/镜像、env、compose、Kong、feed、防火墙快照；对每项备份记录
identity、size/hash/reference 和 readback，任一缺失时不得执行首个生产写操作。应用
同一 release-final H 的增量 migration，并回读 migration ledger 与 schema identity；
部署 API/worker/SSE；真实 build/restart/readback 镜像、commit、migration、health。

deploy 默认离线 dry-run；只有显式 `--apply`、prod target、operator、rollback evidence、
exact H 才可变更。

## 2. 四入口 smoke

系统 CA/hostname 验证 Auth、Business API、Admin API、AI Gateway、version/min-client、
登录/权限/diagnostics；不可 skip，blocking failure 非零退出。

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

最终 public-ingress evidence 必须直接接收并重哈希 provider-sequence 收据、每一步
provider readback、中间 reopened snapshot/可达探针、两次 closed snapshot/不可达探针
和四入口 smoke；仅有 close 后状态加一份 rollback/reopen 计划不得 GREEN。

发布结束 8443 必须关闭。身份不明或失败立即停，不盲重试。

## 4. Prepared 与 COS feed-last

Prepared 绑定 release identity、migration/snapshot、全部 terminal、performance/full gate、
signed assets、deploy/smoke、final 8443 closed。

逐件上传版本资产并无缓存 HTTP size/hash 回读；全部成功后最后上传
`releases.win.json`。旧 `release_to_cos.py` 不得作为正式入口。

## 5. Post-promote

feed 可下载后提升 `MIN_CLIENT_VERSION=2.2.2`；宿主机和 Windows Sandbox 从真实 feed
更新；重验签名、安装、启动、登录、14 视图和四入口。不得重跑完整 terminal/性能/质量。

## 6. main、tag、GitHub Release

main 只 ff-only 到 release-final H；远端 readback 相同；创建/push annotated
`v2.2.2`；tag message 绑定 prepared/post-promote/assets/H；创建并回读正式
GitHub Release。禁止 lightweight tag、不同 H 或替换资产。

若 tag push、GitHub Release 创建或资产上传中断，必须先只读回读；只有现有 tag、
release 和资产的 H、annotation、size、SHA 全部与预期一致时，才可继续尚未完成的步骤；
不得重复创建、覆盖或替换，任一差异立即停止。

## 7. Terminal manifest

独立且不可覆盖，绑定 prepared、post-promote、main、annotated tag、GitHub Release、
release-final H/tree/archive、migration、30,685 snapshot、signed assets 和 deployment。

只有全部一致且：

```text
ready = true
```

才可称为 CostFlow 2.2.2 最终全量上云完成。

## 真实 RED、环境阻塞与证据失效

- 读取输入前失败：`ENVIRONMENT_BLOCKED`，记录命令、阶段、exit 和脱敏错误；
- 完整运行后真实差异：RED；
- 任何 RED 先共同根因 fan-in；
- 真实 RED 需要修改 tracked code 时，必须先完成当时所有仍可安全、有效运行的签前检查
  并按共同根因 fan-in，再回 Phase 2 进行一个修复批次；不得一个失败点创建一个 H；
- 修复后产生的是对失败 H 的单一替代 H，旧 H 立即 superseded，不视为中间交付物；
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
| dirty standalone Gate | 已完成 1 次，不再运行 |
| 根因 fan-in | 当前 dirty batch 1 次 |
| 两份真实 Ramp focused staging | 1 次 |
| 计划成功 exact H | 1 个 |
| exact-H source archive | 1 份 |
| 正式 BUSINESS producer 链 | 1 次 |
| PRODUCT behavior terminal | 1 次 |
| FULL-CLOUD terminal | 1 次 |
| 应用级恢复 | 1 次 |
| 正式性能套件 | 1 次 |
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

这不是掩盖真实失败的“不准重跑”。其含义是：正常成功路径只形成一个 exact H、一份
source archive、一轮正式 evidence chain 和一次最终构建；同一 H 不因计划混乱、逐项
修补、重复 producer、重复完整门或重复构建浪费轮次。真实 RED 需要修改 tracked code
时，必须先完成共同根因 fan-in，再以一个替代 H 按同 H 证据合同重新验证。
