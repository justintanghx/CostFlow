# CostFlow 数据链路修复执行计划 V2

本计划保留 V2 的业务约束、技术设计与验收目标；它不是持续执行授权。

P7 首片及 P7-b 的后续分片授权、实现和验证以 [P7 记录](COSTFLOW_DATA_PATH_REPAIR_V2_P7_PLAN.md)及 [STATUS](COSTFLOW_DATA_PATH_REPAIR_V2_STATUS.md) 为准；下文“仅方案／不启动 P7”是更早的阶段决定，不覆盖后续已批准分片。性能、P6 和 V2 持续目标仍暂停。

## 当前执行边界：调整后范围收口（2026-09-26）

用户确认保留 P1—P5 已验证的性能提升和正确性成果，仅将进一步性能研究与未达标指标延期；P6 继续延期。当前授权完成其余可实施的正确性修复、P7/P8 验收及 P9 非生产交付准备，不恢复 A/B 性能实验或原 V2 持续目标。延期不是达标或豁免：原性能失败、指标、输入规模及环境边界继续保留，最终只可报告“调整后范围”的实际完成状态。

本轮独立总预算最多8小时，起点2026-09-26 12:06:37 UTC，硬截止20:06:37 UTC；此前投入单独结账。修复、测试等待、完整 Gate、文档、提交推送和资源收尾均计入。先复现原 Gate 阻断并做最小修复，再在稳定候选上运行一次完整 Gate，保留原业务断言、真实 PostgreSQL及Qt/TLS隔离要求。至少留约3小时给完整 Gate 与收尾；不自动追加预算。

真实认证账户、第三方下载来源及实机睡眠恢复资格缺失时如实保留阻断，不以本机测试身份替代。生产历史数据清理、签名、上传、部署及发布仍需具体方案与明确授权，不由本次“继续”推定。已验证的 Ramp/Lark 修复及所有用户文件保留。

## 历史执行边界：Lark 修复（2026-09-26）

用户暂停后批准在剩余172分钟内继续 Lark 唯一父流程及非生产验证，恢复起点07:55:52 UTC，硬截止10:47:52 UTC（北京时间18:47:52）；此前消耗不清零。有效 Request No. 为一个父流程，来源时间选择完整版本的规则已由用户确认，见根目录 CONTEXT。当前候选在原导入事务内校验版本与历史连续性，保留受保护物理身份，退休有证据对应的无保护重复键；不执行生产清理。新 `source.delta.lark.v2` 显式承载部分冲突，旧入口遇冲突整笔拒绝。Ramp 自动类别识别成果保留。

实际候选、证据和资格以[STATUS](COSTFLOW_DATA_PATH_REPAIR_V2_STATUS.md)顶部为准。原最终 Gate 已中止且未通过；本窗口不足既定“代码稳定后至少约3小时”的启动条件，不新开完整 Gate，原失败保留。P7/P8及既有P9成果保留；不恢复B/A、性能实验、P6、生产或V2持续目标，全部性能阈值及交付资格仍有效。完成受影响验证与提交推送后等待用户决定，不自动续预算或部署。

## 历史决定（2026-09-22）

- 保留 P1—P5 已验证的正确性及局部收益，**停止继续性能优化；性能验收未完成**。不据现有实验宣称理论不可达或已达最佳成本效益。
- P6 本轮延期，未来单独决定；不新增、初始化或迁移 `analysis_enabled`，不切换 108／330 项目，不实施封存／恢复。当前计算、展示、权限和项目筛选语义保持现状。
- P7 可以在既有正确性基础上另行批准实施，不再依赖 P6 或性能全部达标；这只解除开发依赖，不解除正式 V2／发布资格。具体首个切片见 [P7 实施建议](COSTFLOW_DATA_PATH_REPAIR_V2_P7_PLAN.md)，目前仅完成设计。
- P8 的指标筛选按现有云端授权元数据和现有筛选语义设计；将来是否接入 `analysis_enabled` 随 P6 单独决定。不存在虚构的默认计算开关，也不能把“是否展示”解释成停止计算。
- 本轮仅修订计划／状态、调整 Gate 选择并收口验证、制定 P7 方案。业务代码冻结；不启动 P7、P6、性能实验或生产操作。预算从 2026-09-22 03:41:34 UTC 起，主动工作最多 60 分钟，最终 Gate 最多 180 分钟，总墙钟最多 4 小时。完成后暂停。

本节覆盖下文历史执行顺序；历史实施设计和收据不产生新的授权。

## 1. 执行边界与已经确认的事实

### 1.1 不得改变的要求

1. **总流程保留完整加载、完整查询能力，不恢复 200 行分页模式。**
2. 首次取得完整数据后，编辑和来源更新使用真实变化行增量；不得因普通修改重新下载完整总流程。
3. 原始流程金额、原始流程字段保持来源原值。人工操作写识别字段、拆分字段或明确的覆盖记录。
4. 当前项目的一条拆分行修改，不要求其他项目重新分配，也不强制全部拆分金额重新等于原始流程金额。
5. 权限、版本校验、幂等、人工修改保护、准确金额和跨客户端一致性必须保留。
6. 不通过增加服务器配置、关闭大量项目、只显示首屏或延后权威计算来证明性能达标。
7. 所有原有业务规则以本次对话已经确认的内容为准；历史方案不覆盖本次要求。

### 1.2 原始计划基线身份（历史记录）

- 工作目录：`C:\Users\thuai\Code_project\CostFlow`
- 分支：`main`
- 提交：`c2f889cb7543e94df600895fc70ebdcd45969f2a`
- tree：`5c7123486c2e0d37c4718761c2080fbe5c4a514a`
- 未跟踪：`.codex/`、`.costflow-release/`，全部保留。
- 本地、GitHub main、生产镜像的源码身份已核对一致。
- 本轮没有改代码、写生产或运行完整 Gate。

以上为原始计划制定时的身份，不是当前候选。本轮沿用原目录和既有 `codex/costflow-data-path-repair-v2`，起始 HEAD `1f6aa937b5d0badda308648253d845c34f7773bf`、tree `2488f709e628b34d3f29996a05c78d612f1bdab7`；不重建分支、不创建 worktree、不清理用户文件。后续身份和验证结果见 STATUS。

### 1.3 纠正上一版中的错误解释

| 项目 | 本轮进一步核实的事实 |
|---|---|
| 今天的来源更新 | 25,208／4,383 是输入行数；进入来源变更集合的是 **250／193 条**。它们仍需区分真正影响成本的变化和来源位置等变化。 |
| “330 个项目” | 是代码扩大后的任务范围，不能解释为用户实际修改涉及 330 个项目。 |
| 来源更新全局化 | `source_batch_id` 非空就被判为全局写；正常导入还递增全局依赖版本，使未改项目同时失效。 |
| 单项目编辑全局化 | 项目之间共享流程的关系被递归展开，并被用作财务写集合。真实函数已复现：仅修改 A 的独有行，却得到 A、B、C 三个写项目。 |
| 供应商任务 34,381 行 | 返回值是全库存量，不能等同于重新识别数量。但代码确实会为统一版本号而改写全组织识别行。 |
| 几 GB 的存储 | 原始来源记录 34,383 行，整行存储约 **62.64 MiB**；项目历史快照的 `input_proof` 却占 **2.14 GiB**。 |
| 重复证明内容 | 最新 438 个项目各保存相同的 2,219 个终态任务 ID，合计约 **35 MB**；同一集合已经存在共享表中，仅约 **80 KB**。 |
| 完整传输 | 服务端已有 gzip 和流式响应，但仍重新解压、压缩；客户端整包读取、解码，失败后又尝试解码。 |
| 客户端数据膨胀 | 一个真实 777 行 FLOW 样本：gzip 约 0.79 MB，解压 JSON 约 5.60 MB，Python 对象约 15.24 MB；尚未包含全部 Grid 副本。 |
| 完整读取 SQL | 约四十次内部复杂查询拼装完整结果，并额外扫描构建完整性清单。 |
| 编辑延迟 | 普通 ACK 返回后继续排重建任务、重新取整视图；识别科目、供应商、项目等没有完整的行级增量通道。 |

数据库物理大小包含 TOAST、索引及可复用空间，不能直接等同于业务净数据或 Excel 压缩文件大小；但上述实测已经证明，**重复依赖证明和重复表示是明确的软件问题**。[PostgreSQL 大小统计说明](https://www.postgresql.org/docs/15/functions-admin.html#FUNCTIONS-ADMIN-DBSIZE)

---

## 2. 固定实现结构与执行顺序

执行者按以下顺序完成。每包必须通过指定检查，再进入依赖它的下一包。

| 实施包 | 内容 | 前置 |
|---|---|---|
| P0 | 固定复现、建立阶段计数和性能基线 | 无 |
| P1 | 精确变更范围，消除错误全局化及全表版本改写 | P0 |
| P2 | 依赖证明共享、项目独立版本、停止整组织复制 | P1 |
| P3 | 单元格同步权威提交和小型 ACK／SSE 增量 | P1、P2 |
| P4 | 一次扫描生成完整 FLOW、紧凑传输和完整缓存 | P1、P2 |
| P5 | 客户端单份基础数据、局部更新、显示计算 | P3、P4 |
| P6 | “是否计算”、封存和恢复；本轮延期 | 未来单独决定，当前无实施授权 |
| P7 | 流水比对、编辑、成本基准和核算；仅方案 | P1—P5 已验证正确性；另行授权，不依赖 P6 或性能验收完成 |
| P8 | 会话、导航、更新时间、下载、指标筛选 | 另行授权；现有语义，无 P6 开关依赖 |
| P9 | 验证提速、生产等价演练、交付 | 完整业务及性能资格仍未完成；P6 范围待单独决定，不默认为完成或豁免 |

### 职责划分

| 云端负责 | 客户端负责 |
|---|---|
| 权限、稳定身份、识别规则、原始事实、人工覆盖、金额计算、合同及预算规则 | 格式、数字＋英文描述、颜色、筛选、排序、分组、展开、虚拟绘制、导出排版 |
| OCC、幂等、审计、事务、版本和跨客户端发布 | 即时编辑草稿、待提交状态、局部重绘、已验证数据缓存 |
| 最终权威成本及汇总 | 基于完整已验证数据的查询和展示合计 |

客户端即时反馈不能冒充云端完成；云端也不得承担每次滚动、筛选、格式化和分组的重复工作。

---

## 3. P0：先固定可复现信号和计数口径

扩展现有诊断与性能采集入口，不另建一套通用运行器：

- [phase9_projection_performance_collect.py](/C:/Users/thuai/Code_project/CostFlow/scripts/phase9_projection_performance_collect.py)
- [phase9_staging_client_performance.py](/C:/Users/thuai/Code_project/CostFlow/scripts/phase9_staging_client_performance.py)

### 必须记录的字段

每次操作绑定同一个 `operation_id`，记录：

```text
input_rows
source_changed_rows
provenance_only_rows
financial_changed_leaf_rows
write_project_count
read_dependency_count
comparison_project_count
sql_statement_count
rows_read
rows_written
request_bytes
response_compressed_bytes
response_decoded_bytes
queue_ms
db_read_ms
compute_ms
db_write_ms
publication_ms
transfer_ms
decode_ms
grid_prepare_ms
gui_apply_ms
click_to_authoritative_display_ms
```

要求：

- 业务变化、来源变化、财务变化分别计数。
- `rows_read/rows_written` 不得用“表总行数”代替。
- 不输出完整 payload、令牌或原始业务正文。
- 总耗时始终保留，不能只展示最快的阶段。

### 先固化三个失败用例

1. **范围扩张：**A 有独有流程 r0 和与 B 共享的 r1；B 又有与 C 共享的 r2。仅修改 A.r0 的科目，财务写集合必须只有 A。
2. **下载供应商丢失：**从真实勾选入口输入识别供应商 Home Depot，生成目录必须是 Home Depot，不能是 Unknown Supplier。
3. **完整 FLOW 内存和请求放大：**记录当前完整构建的 SQL 次数、重复扫描、解码次数和 Grid 副本，不以 777 行样本代替完整规模验收。

历史 250／193 条变化的详细归因，只有在恢复了对应的前一权威状态后才计算。相邻两次 `incremental` 请求不能直接当作完整前后快照。

---

## 4. P1：修复“少量变化变成全局处理”

主要入口：

- [source_import_changes.py](/C:/Users/thuai/Code_project/CostFlow/business_api/source_import_changes.py)
- [dependency_scopes.py](/C:/Users/thuai/Code_project/CostFlow/business_api/dependency_scopes.py)
- [project_publication_inputs.py](/C:/Users/thuai/Code_project/CostFlow/business_api/project_publication_inputs.py)
- [postgres_repository.py](/C:/Users/thuai/Code_project/CostFlow/business_api/postgres_repository.py)
- [vendor_supplier_jobs.py](/C:/Users/thuai/Code_project/CostFlow/business_api/vendor_supplier_jobs.py)

### 4.1 分开三个范围，禁止互相代用

```text
write_project_ids
    真正发生权威成本事实变化的项目。

read_dependency_keys
    为计算和并发校验必须读取的来源、主数据、合同等依赖。

comparison_project_ids
    流水匹配候选发生变化，需要重新核对的项目。
```

新任务使用：

```json
{
  "scope_version": 2,
  "scope_kind": "records",
  "source_records": [],
  "write_project_ids": [],
  "comparison_project_ids": [],
  "global_reason": null
}
```

固定约定：

- 新任务的 `business_compute_jobs.project_ids` 只表示财务写项目。
- 空数组表示没有项目需要计算。
- 只有 `scope_kind="global"` 加服务端生成的合法原因，才允许全局任务。
- 批次 ID、读取锁范围、共享流程闭包都不能自动生成全局写权限。
- 旧任务保留原语义；切换前处理或明确终结旧任务，不能用新规则重新解释在途任务。

### 4.2 来源更新算法

按顺序执行：

1. 解析来源，取得稳定 `record_key`。
2. 比较旧、新来源内容，分别分类新增、恢复、删除、内容变化、仅来源位置变化。
3. 在覆盖旧数据前，批量读取本次来源记录的旧权威叶行。
4. 调用现有识别和拆分算法生成新叶行，保留人工覆盖、人工删除和稳定拆分身份。
5. 按稳定叶行身份比较旧、新**权威业务输出**。
6. 只把真正变化叶行的旧、新项目加入财务写集合。
7. 独立计算流水候选失效集合。
8. 同事务保存来源变化、精确依赖版本、操作记录及后续任务。

具体边界：

| 变化 | 财务范围 |
|---|---|
| 仅文件路径、导入时间 | 不重算成本 |
| 仅来源工作表、原始行号 | 更新溯源；权威金额和归属未变则不重算 |
| 新增叶行 | 新项目 |
| 删除叶行 | 旧项目 |
| 叶行 A→B | A、B |
| 同一流程拆给多个项目，只改 A 的识别金额 | 仅 A |
| 来源变化实际改变多个项目的叶行 | 仅这些实际改变的项目 |
| A 的流程变化影响 B 的流水候选 | A 财务更新；B 比对失效，不自动重算 B 成本 |

### 4.3 必须同时删除的错误放大条件

不能只修一处：

- `projection_global_write()` 不再因为 `source_batch_id` 非空而返回全局。
- 普通来源差分不再递增全局规则修订。
- 任意旧项目明细包的目录 hash 不一致，不再触发全局财务修复。
- `_batch_scopes()` 不再通过共享流程递归扩大财务写集合。
- `lock_project_publication_snapshot()` 不再把锁保护范围回写成财务写项目。
- `prepare_project_rollup_inputs()` 不再把空项目数组解释为全部项目。
- 任务等待逻辑根据明确范围判断冲突，不再用空数组代表“与所有任务冲突”。

真正修改共同识别规则时，仍允许计算全部实际受影响记录；必须写明原因，并由记录输出差分决定财务项目。

### 4.4 消除供应商全表物理写入

移除仅为统一 `output_revision/updated_at` 而执行的组织级 UPDATE。

改为：

- 每行记录自己的真实输入版本和内容 hash。
- 输出头保存当前发布版本。
- 只更新内容或真实输入依赖变化的识别行。
- 完整性验证检查身份覆盖及输入匹配，不要求所有行带相同输出版本号。

### 4.5 来源上传也改成差分协议

新来源导入协议采用两阶段：

1. **核对：**客户端提交来源、基准版本、完整／部分模式及稳定记录身份和内容 hash 清单。
2. **提交：**服务端返回需要上传的记录；客户端只上传新增或改变的记录正文及明确删除集合。

服务端必须自行验证：

- 基准版本未变；
- 未上传记录确实存在且 hash 一致；
- 完整导入的最终身份集合及内容根正确；
- 部分导入未出现的记录保留；
- 客户端不能凭一个 hash 声称任意内容已经存在。

保存完整源内容的逐记录 hash，组合来源内容根；不得为每次 200 行变化把 25,000 行完整正文拉到 Python 再序列化。

### P1 验收

用 25,208 行输入、200 行真实变化、12 个实际项目：

- 财务写项目恰好 12 个。
- 未变项目的财务值、证明、版本不改变。
- A→B→C 复现改为只写 A。
- 单行供应商修改后，其他识别记录的内容、`updated_at` 和物理行版本不变。
- 全部 438 项目都启用计算时仍满足上述条件，不能靠关闭 330 项目通过。

---

## 5. P2：消除重复证明与整组织快照复制

主要入口：

- [project_analysis_outputs.py](/C:/Users/thuai/Code_project/CostFlow/business_api/project_analysis_outputs.py)
- [project_rollup_jobs.py](/C:/Users/thuai/Code_project/CostFlow/business_api/project_rollup_jobs.py)
- [deferred_project_publication.py](/C:/Users/thuai/Code_project/CostFlow/business_api/deferred_project_publication.py)
- [project_runtime_outputs.py](/C:/Users/thuai/Code_project/CostFlow/business_api/project_runtime_outputs.py)

### 5.1 先复用已有终态覆盖集合

新增 proof 版本：

```json
{
  "schema_version": 2,
  "org_id": "...",
  "project_id": "...",
  "inputs": {},
  "publication": {
    "terminal_coverage_hash": "..."
  }
}
```

实施要求：

1. 复用现有 `business_project_terminal_coverage`。
2. 对规范化、排序、去重后的任务 ID 集合计算现有集合 hash。
3. 同一组织、同一集合仅保存一次。
4. 每个项目 proof 只保存引用。
5. 批量读取时，相同集合只读取、解析、验证一次。
6. proof hash 覆盖引用；集合 hash 覆盖完整集合。
7. 引用不存在、集合被篡改、新失败任务未被正确覆盖时，仍明确失败。
8. 兼容读取旧 proof，不改写旧 proof 的内容和既有 hash。

**不得以删除历史任务、忽略失败、清空证明来缩小存储。**

### 5.2 项目财务采用独立版本

新增每项目不可变财务版本表，字段固定为：

```text
org_id
project_id
financial_revision
values
input_proof
input_hash
content_hash
created_at

PRIMARY KEY(org_id, project_id, financial_revision)
```

当前项目 head 指向该项目财务版本。

组织层只保存小型“项目→版本”映射或本次变化项目集合，不再复制全部项目的 `values + input_proof`。

修改所有消费者：

- 项目读取：读取该项目 head。
- 总汇总：在一个数据库一致性快照内读取授权且启用项目的 heads。
- 报告／历史快照：保存当时选中项目的版本映射。
- 局部编辑：仅为真正改变的项目新增版本。
- 无财务变化：不生成新的财务版本。

### 5.3 runtime 和导入审计去重

- 完整 runtime 只持久化一种 canonical 压缩正文；用于 SQL 查询的必要字段保留为小型列和 manifest。
- 不长期同时保存完整 JSONB 和完整 gzip。
- 公共字典、列定义、权限路由模板按版本共享。
- 项目数据只保存本项目事实和公共对象引用，不复制完整组织候选目录和空科目模板。
- 新导入审计保存请求摘要、来源版本、变化集合及必要的前后记录引用，不重复保存全部未变来源行。
- 原始输入及历史人工记录保持可追溯；不得为了省空间丢失恢复所需内容。

### 5.4 历史迁移与磁盘回收分开

顺序固定：

1. 部署同时读取旧版和新版的服务端。
2. 在生产等价恢复环境迁移并逐项目核对。
3. 新写入切到新版。
4. 验证历史报告、撤销、账单、封存和回退。
5. 生成无引用派生历史的明确清单。
6. 执行获准的历史清理。
7. 分别报告逻辑大小、表物理大小及实际磁盘回收量。

普通 VACUUM 不能被报告为“已归还磁盘”。需要压缩表物理空间时，单独安排维护窗口、锁影响、空间预检和恢复步骤；不在线盲目执行全库清理。

### P2 验收

- 最新 438 个项目相同的 2,219 个任务 ID，只保存一个约 80 KB 的集合。
- 一次 A 项目修改不新增 B—其他项目的财务快照。
- 100 次备注修改不产生 100 轮项目财务版本。
- 旧历史结果仍是历史金额，不通过关联当前数据把历史改成今天。
- 重复终态列表的存储量降低至少 95%；不对真实业务数据设置没有依据的“100 MB 总上限”。

---

## 6. P3：普通编辑在一次事务内完成权威成本更新

### 6.1 使用现有修改入口，增加窄型内部计算接口

```python
derive_edit_impact(before, after, field) -> EditImpact
load_financial_inputs(cur, impact) -> FinancialInputs
compute_financial_patch(inputs, impact) -> FinancialPatch
publish_committed_delta(cur, operation, patch) -> CommittedDelta
```

约束：

- 复用已有财务领域函数。
- `compute_financial_patch` 不访问数据库、不启动子进程、不发网络请求。
- 全量计算和局部计算调用同一组金额、合同和人工锁定规则。
- 不写第二套近似成本算法。

### 6.2 字段与计算范围固定

| 字段 | 修改对象 | 重算范围 |
|---|---|---|
| 识别科目代码 | 当前叶行 | 旧、新科目及祖先、相关合同、本项目 |
| 识别供应商 | 当前叶行覆盖 | 相关供应商汇总、匹配候选；确实影响合同关系时处理对应合同 |
| 识别项目名称 | 当前叶行，解析为授权项目 ID | 旧、新两个项目 |
| 识别拆分金额 | 当前叶行 | 本项目相关科目、合同及汇总 |
| 计入动态成本 | 当前叶行覆盖 | 本项目相关财务事实 |
| 备注 | 当前叶行文本 | 展示和审计，零财务重算 |
| 合同归属 | 当前叶行关联 | 旧、新合同相关范围 |
| 原始流程字段 | 不提供新编辑路由 | 保持来源原值 |

### 6.3 事务步骤

1. 验证身份、项目权限、字段、幂等键和基准 revision。
2. 读取叶行 before，由服务器推导旧、新范围。
3. 按固定顺序锁定必要项目和叶行，再验证 ownership/revision。
4. 写人工覆盖及人工修改状态。
5. 生成当前叶行权威 after。
6. 批量读取受影响科目、合同、预算及人工锁定输入。
7. 执行同一领域算法，写权威叶行、受影响财务事实和项目版本。
8. 写审计及 outbox 事件。
9. 提交事务。
10. 返回包含最终规范数据的小型 ACK。

失败必须整事务回滚。不能先返回“成功”，再把本次必须完成的成本计算放进通用重建队列。

报告排版、图表布局、候选推荐重新排序可以后续执行，但本次权威金额、分组归属和合计已经提交。

### 6.4 ACK 与 SSE

扩展现有响应，加入：

```text
client_mutation_id
operation_id
event_sequence
base_versions
target_versions
upserted_leaves
deleted_leaf_ids
changed_financial_facts
changed_dictionary_refs
target_content_roots
```

`upserted_leaves` 必须包含：

- 稳定行身份和 revision；
- 识别项目、供应商和科目的 ID、名称、英文描述；
- 准确金额；
- 人工编辑状态和字段状态；
- 所属分组和编辑权限绑定。

客户端验证并一次性应用行、分组、颜色和合计，普通成功编辑不再请求完整视图。

### 6.5 并发规则

- 同字段连续编辑按顺序提交，使用上一 ACK 的 revision。
- 不同项目可独立提交。
- 同行冲突明确展示服务器值和用户草稿，不静默覆盖。
- SSE 早于 ACK、重复到达时按操作 ID 和版本去重。
- 缺事件先补增量；只有无法衔接时才重新取得相关完整范围。
- 网络结果不确定时复用同一幂等键查询／重试，不生成第二次成本。

### P3 必须通过的金额用例

- 合同承诺 100，归属实际费用 90→110→80，按现有规则验证成本 100→110→100。
- 父级人工待发生锁和人工已发生覆盖保持。
- 同一流程拆分到几十项目，只修改 A 一行，其他项目金额和财务版本不变。
- 原始金额 10,000，A 识别金额 4,000、B 为 6,000；A 调整为 3,500 后，B 仍为 6,000，原始金额仍为 10,000，允许识别合计为 9,500。

---

## 7. P4：完整 FLOW 一次构建、一次传输

主要入口：

- [postgres_read_models.py](/C:/Users/thuai/Code_project/CostFlow/business_api/postgres_read_models.py)
- [runtime_snapshot_builder.py](/C:/Users/thuai/Code_project/CostFlow/business_api/runtime_snapshot_builder.py)
- [runtime_snapshot_transfer.py](/C:/Users/thuai/Code_project/CostFlow/business_api/runtime_snapshot_transfer.py)
- [cloud_runtime.py](/C:/Users/thuai/Code_project/CostFlow/costflow/services/cloud_runtime.py)

### 7.1 一次数据库一致性扫描

增加专用完整读取函数：

```python
iter_complete_flow_projection_at_revision(
    org_id, authorized_scope, flow_revision
)
```

在一个 repeatable-read 只读事务中：

1. 读取已发布 FLOW head。
2. 读取必要的共享字典、权限和汇总。
3. 按稳定顺序扫描全部授权叶行。
4. 同步完成计数、行 hash 和紧凑编码。

数据库游标可以内部缓冲读取，但不能调用约四十次完整页查询，也不能建立 `pages → merged → normalized` 三份结果。

### 7.2 必须改掉的 SQL

- 合同归属改成按 `(org_id, row_id)` 的索引关联，删除每轮聚合全组织合同关联 JSON 的路径。
- 同流程 sibling 信息按唯一 record 一次聚合并共享。
- 科目 token 和描述按唯一 token 解析一次；已识别结果直接读取。
- 调整历史按记录批量取得，不逐叶行重复扫描。
- 完整性 hash 随本次扫描生成，不再额外执行一次同样的全行查询。
- manifest 常规读取只读取小型 head，不触发全量构建。
- FLOW 就绪不依赖所有项目财务包和报告就绪。

### 7.3 固定新传输协议

新客户端协商 `flow_bundle.v1`，老客户端继续使用原 JSON 协议。

新协议为**一个 HTTP 响应中的 gzip NDJSON 完整包**，不新增 Arrow、Parquet、Redis 等依赖。

帧类型：

| 帧 | 内容 |
|---|---|
| `header` | 协议、授权范围、FLOW revision、预期行数、字段顺序、类型、模板版本、汇总版本 |
| `dictionary` | 按版本共享的字典和编辑模板 |
| `rows` | 稳定身份、版本及值数组；非默认样式和权限例外 |
| `end` | 实际行数、完整内容根、正文摘要、完成标志 |

明确规则：

- 无 `next_cursor`，无用户“加载下一页”动作。
- 帧按字节缓冲，属于同一个完整响应，不是分页功能。
- 全部收到并验证 `end + EOF` 才能激活完整新版本。
- 未收到最后一部分时，不得标为完整成功。
- 旧完整版本继续可见，新候选单独准备。
- 用户偏好不再通过解压、重压整个正文插入；独立保存为小型元数据。

### 7.4 去掉每行重复的描述对象

- 字段名只在 header 中出现一次，行使用值数组。
- 结构字段只保存一份。
- 候选目录只保存一份。
- `field_mutations` 固定路由提升成共享模板；行只保留目标身份、版本和模板引用。
- 模板不能包含可执行表达式，客户端不能通过模板绕过服务端权限。
- 原始字段不因优化被替换为识别值。
- 新协议不提供原始流程金额修改路由。

### 7.5 客户端只流式解析一次

使用 `HTTPX client.stream()`，逐块读取并解码，不对完整成功响应调用 `.read()`、`.text`、`.json()`。[HTTPX 流式读取说明](https://www.python-httpx.org/quickstart/#streaming-responses)

同时修复旧协议：

- 成功正文只解析一次。
- `MemoryError` 不进入第二次文本解码。
- JSON 格式错误不作为网络错误重下整包。
- 错误正文只读取有界长度。

---

## 8. P5：完整数据常驻一份，变化只更新相关部分

### 8.1 客户端基础数据结构

建立轻量 `FlowRowStore`，复用现有 Grid：

```text
immutable_rows
row_id_to_position
shared_dictionaries
shared_edit_profiles
display_order
pending_overlays
row_format_cache
```

固定行为：

- 基础业务值只保存一份。
- 筛选、排序、隐藏使用行 ID／索引列表，不深复制全表。
- 下拉候选建立一次 label/value 索引，不逐行遍历完整候选列表。
- 单元格按需要格式化并缓存，不在打开时对四万行全部列生成多份显示字符串。
- 分组头独立于业务叶行，不进入金额去重集合。
- 导出遍历完整 row store，不能仅导出当前窗口。

### 8.2 行级增量与内容根

新协议固定使用 256 个 hash 桶：

```text
bucket_id = SHA256(row_id UTF-8)[0]
```

- 行 hash 覆盖业务值、身份、版本及权限绑定。
- 桶 hash 按稳定行身份排序后组合。
- 总根覆盖 schema、字典、范围、汇总和 256 个桶 hash。
- 修改一行只更新其桶及总根。
- 不再拼接整表 `content_blob` 或重建四万条内容区间。
- 新算法使用新版本字段，不冒充旧 canonical hash。

增量固定包含：

```text
base_revision / base_root
target_revision / target_root
event_sequence
upserts / deletes
dictionary_changes
changed_bucket_hashes
footer / total_count
```

验证通过后一次性切换。

本地缓存按加密块保存，保持现有账户和组织隔离；不为每个单元格调用一次加密，也不为每次编辑再保存完整四万行副本。

### 8.3 格式、颜色、位置一次更新

科目显示使用“数字＋英文描述”。

人工修改沿用现有 `state="user"`、`USER_EDITED` 显示规则；警告状态仍保留其优先级。更新相关 Qt roles，并使用行插入、删除、移动或局部 `dataChanged`，保留选择、滚动和展开状态。[Qt 模型更新接口](https://doc.qt.io/qt-6/qabstractitemmodel.html)

普通编辑不得触发整表 reset、整表 deepcopy 或整包下载。

---

## 9. P6：项目“是否计算”、封存和恢复（延期，非本轮实施）

下列为保留的原设计，未来是否采用及其前置条件另行决定。108／330 是历史规划分组，不是当前操作指令；本轮不分析或实施本节功能。

在项目信息新增 `analysis_enabled`，独立于“是否展示”。

### 初始化和筛选

- 使用现有有效“是否展示”解析函数初始化。
- 原规划为 108 是、330 否；只有未来批准此设计及迁移后才重新核对。
- 新项目默认否。
- 成本汇总：展示是且计算是。
- 指标：计算是。
- 当前总报告：来自计算是项目的项目报告。
- 总流程始终独立覆盖全部授权流程。

### 关闭计算

在同一项目状态变更中：

1. 保存关闭时的项目版本。
2. 保留原始资料、导入预算合同流水、人工识别、拆分、金额、备注、删除记录、匹配决定和审计。
3. 标记项目停止财务计算，不再进入当前成本和指标汇总。
4. 取消尚未执行的纯派生任务，运行中结果不得重新激活该项目。
5. 只释放没有历史报告、人工快照或其他保留引用的自动派生内容。

### 重新启用

- 获取当前来源和保留的人工内容。
- 完整计算该项目。
- 成功后一次性激活，失败保留资料和明确错误。
- 不修改其他项目。
- 不把关闭计算理解成删除原始业务数据。

当前不接入此开关；未来前置条件和范围另行决定。不得用关闭计算掩盖性能差距，也不得阻塞已独立批准的 P7 开发。

---

## 10. P7：流水比对和成本核算的完整实现

以下已确认的业务规则全部保留。现有代码只是部分基础，不等于本节已完成；差距、首个真实用户切片、接口／持久化边界及预算见 [P7 实施建议](COSTFLOW_DATA_PATH_REPAIR_V2_P7_PLAN.md)。本轮仅设计，不实施。

主要入口：

- [financial_ledger.py](/C:/Users/thuai/Code_project/CostFlow/costflow/app/controllers/financial_ledger.py)
- [financial_ledger_dialog.py](/C:/Users/thuai/Code_project/CostFlow/costflow/views/financial_ledger_dialog.py)
- [financial_ledger.py](/C:/Users/thuai/Code_project/CostFlow/costflow/services/financial_ledger.py)
- [financial_ledger_accounting.py](/C:/Users/thuai/Code_project/CostFlow/business_api/financial_ledger_accounting.py)

### 10.1 自动取得比对数据

本地解析后立即启动项目候选读取：

- 当前项目全部流程叶行，包括未计入动态成本的行。
- 当前项目没有匹配到的流程号，再批量查询授权的其他项目。
- Ramp 按项目、供应商候选及金额取得候选。
- 不依赖总流程是否已经在本机完整打开。

候选读取必须是只读能力，不执行核算，不自动修改计入标志。

### 10.2 匹配规则

- 流水原始符号保留：负数付款、正数退款。
- 有流程号：按项目、流程号、确认的收款单位／供应商身份归组。
- 多次付款可以合计；不同供应商不得合并。
- 不同来源或稳定记录存在歧义时，提供候选，不自动任选。
- 精确名称标准化仅处理 Unicode、大小写及空白等明确规则。
- 缩写、近似名称用模糊分数排序，显示依据，不把相似度直接当权威身份。
- Ramp 自动匹配必须金额、供应商身份及候选唯一性满足条件；重复金额或重复收款单位不能被去重。
- 用户可以纠正自动匹配，选择多个明确候选、解除匹配、指定无匹配及排除。

### 10.3 比对界面

分类固定为：

1. 匹配一致；
2. 金额差异；
3. 本项目未计入动态；
4. 其他项目命中；
5. 流水独有；
6. 流程独有；
7. 待确认；
8. 已排除。

每组显示左侧流水、右侧匹配叶行、双方合计、差额、匹配依据、当前决定及修改状态。选择一侧时另一侧定位对应行。

### 10.4 决定和编辑数据结构

增加版本化决定：

```text
decision_id
line_ids
leaf_ids
action
cost_basis
allocations
allow_cross_project_cost
expected_ledger_revision
expected_leaf_revisions
candidate_revision
```

其中：

- `action`：确认匹配、无匹配、排除。
- `cost_basis`：原识别金额、流水净额、自定义金额。
- `allocations`：当前项目叶行及分配金额。
- 一条流水不能同时进入两个核算组。
- 同一叶行不能在同批次接受两个互相矛盾的成本基准。
- 候选更新只使受影响决定失效，不清空用户全部操作。

### 10.5 落账行为

- 选流水金额且当前项目只匹配一条叶行：直接修改该行识别拆分金额。
- 当前项目匹配多科目叶行：用户编辑本项目内分配，合计必须等于选定金额。
- 其他项目拆分金额不修改、不要求重新分配。
- 本项目未计入动态的匹配叶行：核算时改为计入，提示并变色；不能修改整条来源记录而影响其他项目。
- 跨项目命中：明确确认后可在本项目新增无流程成本，展示重复计入提示，不自动移动原项目流程。
- 流水独有：补齐日期、科目、供应商、内容等必要信息后生成无流程成本。
- 流程独有：提示核对，不自动删除。
- 合同和人工已发生／待发生规则继续生效；提交前展示规则作用后的成本影响。

### 10.6 真实业务编辑、重导入及导出

- 比对页可以打开有权限的真实流程编辑和删除操作。
- “排除本次核算”与“删除业务数据”是两个独立操作。
- 原始流水保留，更正采用覆盖和操作记录。
- 完整／部分导入分别处理缺失行，人工修改和删除必须保留并列出冲突。
- 核算使用项目原子批次、OCC 和幂等。
- 未明确排除的歧义组阻止最终核算；不得偷偷跳过后显示全部成功。

Excel 导出包括总览、分类结果、流水明细、流程拆分明细及调整记录，提供表头冻结、筛选、金额格式、颜色图例和版本时间。导出不触发核算。

---

## 11. P8：其余问题的明确修复点

| 问题 | 实施要求 | 验收 |
|---|---|---|
| 会话失效 | 移除固定七天绝对期限；保留短期 JWT 和已有共享刷新。令牌过期先执行一次受身份保护的刷新。临时网络失败可恢复；明确撤销才要求重登录。统一窗口收尾，删除重复退出确认路径。 | 跨过期点、长时间闲置、睡眠恢复、断网重连、新登录覆盖旧回调、管理员撤销、退出无双弹窗和残留线程。 |
| 汇总双击 | 在 `NavigationMixin` 共用“进入项目”动作；目录未准备好则保存导航意图、加载后继续。成功一次性提交项目 scope、默认科目视角、一级菜单及二级选中。失败不保存成功级联。 | 冷启动双击、已有其他项目选中后双击、侧栏折叠／展开均一致。 |
| 更新时间 | 身份和 runtime 初始化完成后调用现有来源状态读取。按账户隔离保留最后成功值；失败不覆盖；无财务变化但来源更新成功时仍更新时间。 | 退出再登录、应用重启、断网、旧回调晚到、不同账户切换。 |
| 下载供应商 | 勾选入口按 SelectionResolver 的嵌套结构传递 `values/raw_cells`，不要扁平化后丢字段。识别供应商优先，保留目录净化、碰撞和路径保护。 | 从真实勾选入口下载，核查实际目录；重试仍使用原目录和供应商。 |
| 指标筛选 | 项目类型、负责人和项目集合从有权限的云端元数据获取，保持现有计算、展示及项目筛选语义。不得恢复本地业务表读取。`analysis_enabled` 接入随未来 P6 单独决定，不构造默认值。 | 类型筛选、负责人筛选、无结果、权限缩小与现有项目集合一致；启停计算的集合验收随 P6 延期。 |

会话截图的确切诊断编号尚未精确对应，本包不能声称“已经证明截图就是七天期限导致”；必须通过真实过期和退出入口复现并验证。

---

## 12. P9：验收阈值、测试组织和交付

### 12.1 固定性能验收，不再使用上一版 3 秒／60 秒标准

以下是**实施后必须达到的验收上限，当前尚未达到**。

参考环境：现有服务器配置；完整约四万至五万叶行；438 项目全部参与。原 108 启用的对照随 P6 延期，不为测试关闭项目。网络参考为 RTT≤100 ms、有效吞吐≥20 Mbps，同时单独记录真实用户网络下的端到端结果。本机 loopback、合成输入、测试会话的诊断基线不能替代这些资格。

| 路径 | 验收要求 |
|---|---|
| 编辑后的本地完整格式与待提交反馈 | P95≤50 ms |
| 普通单叶行修改的服务端事务＋权威计算 | P95≤200 ms |
| 发起客户端确认显示 | 一次实际 RTT＋≤300 ms，不等待后续整项目任务 |
| 独立客户端收到 SSE 后应用 | P95≤100 ms |
| 200 行真实变化、≤20 实际项目 | 来源差分提交至当前页面权威结果≤5秒；完整点击至完成时间同时报告 |
| 首次完整 FLOW | 全部行收到、验证且可查询≤15秒；不能用首屏代替 |
| 内存中完整 FLOW 再次打开 | ≤300 ms，未变化不下载正文 |
| 四万行本地筛选／排序 | P95≤200 ms，不请求服务器重建视图 |
| 普通单元格请求＋ACK | 无附件、无大段备注场景合计≤128 KiB |
| 单次完整构建额外服务器内存 | ≤256 MiB |
| 完整 FLOW 加载额外客户端内存 | ≤384 MiB；100 次编辑／切换后无持续增长 |

若原始备注等不可压缩内容导致包体超过预计，必须给出字段级字节统计，先消除重复表示；不能截断业务内容或默默放宽限制。

未达标项保持未完成；当前停止追加性能优化，后续必须另获授权。不能把“已保存、仍在准备”、ACK 或任务结束算作权威业务完成。

### 12.2 测试入口与新增契约

扩展现有测试，不建立平行测试框架。

常规候选 Gate 使用 `gate_a/b/c and not performance_experiment`。只有 `test_preseed_flow_startup_postgres.py` 和 `test_v2_performance_baseline_postgres.py` 标为独立性能实验；保留原 opt-in 开关、隔离数据库／截止时间保护、全部业务和性能断言以及历史 RED。模块隔离收集与执行使用同一选择表达式。C lane 的真实数据库要求、零 skip、失败阻断不变，不增加 skip 白名单。

两个实验仍可在**独立批准**后按文件入口、原运行参数和环境执行；标记或环境变量本身不代表用户授权。当前P9运行保留常规完整Gate，并核对仅排除这两个实验；不运行独立实验。常规 Gate 通过不证明性能、40,000 行双 GUI 全链路或参考环境资格。

移出实验前核对的强制正确性覆盖（这些模块仍在原 lane）：

| 实验内必要合同 | 常规强制覆盖 |
|---|---|
| 完整接收、根／scope／版本、缓存恢复和损坏拒绝 | `test_runtime_snapshot_transfer.py`、`test_cloud_runtime.py`、`test_publication_flow_identity_postgres.py`；真实 HTTP／PG 完整登记、独立进程及实际 DPAPI 检查保留 |
| 单叶行增量、金额／原值、OCC／幂等、回滚、其他项目隔离 | `test_publication_flow_identity_postgres.py` 的 scalar/full context 矩阵、`test_cloud_edit_responsiveness_postgres.py`、`test_project_publication_inputs_postgres.py` |
| 来源未变行不写、真实增量、人工保护、失败／取消和重放 | `test_source_refresh_postgres.py` 的 inventory、scoped refresh、批次 rollback 和 before-image／现有 worker 发布合同 |
| 冷读与增量元数据／根，拒绝错误内容及过期版本 | 上述 source refresh 对照完整 HTTP 读取的 `target_context` 和 root，并篡改元数据／回执；`test_source_flow_context.py` 覆盖组织／选择集计数、零行项目及未识别行；runtime 的 metadata／scope／revision 拒绝矩阵 |
| 双端真实编辑和缓存收敛 | `test_cloud_edit_responsiveness_postgres.py` 两个 Qt 窗口、独立 runtime／缓存、真实 HTTP／PG／SSE；不是 40,000 行独立双 GUI 进程资格 |

未发现必须依靠这两个 opt-in 入口才能保留的基础正确性断言。新增 `test_quality_gate_selection.py` 检查真实 runner 命令及其失败政策；全量 collect-only 对照必须仅移除两个实验节点，新增编排回归节点，不能减少其他测试。性能分布、持续内存、目标规模混合操作和完整参考终端仍由独立实验／资格验证承担，尚未完成。

**范围与来源：**

```powershell
python -m pytest -q tests/test_source_refresh_postgres.py tests/test_project_publication_inputs_postgres.py tests/test_dependency_scopes_postgres.py tests/test_vendor_supplier_projection_jobs.py
```

**证明与发布：**

```powershell
python -m pytest -q tests/test_deferred_project_publication_postgres.py tests/test_deferred_project_publication_api_postgres.py tests/test_project_facts_publication_postgres.py
```

**传输与客户端：**

```powershell
python -m pytest -q tests/test_runtime_snapshot_transfer.py tests/test_runtime_query_transfers_postgres.py tests/test_publication_flow_identity_postgres.py
```

**流水：**

```powershell
python -m pytest -q tests/test_financial_ledger.py tests/test_financial_ledger_dialog.py tests/test_financial_ledger_postgres.py tests/test_financial_ledger_desktop_postgres.py
```

其他界面修复扩展各自现有测试。测试必须经过真实调用链，不再仅把导航或提交函数 stub 掉、只断言参数正确。

必须增加的跨层断言：

- 完整包在最后一帧前不能激活。
- 单行编辑没有完整 FLOW GET。
- 修改 A 后 B、C 的财务版本不变。
- 未改供应商记录没有物理 UPDATE。
- 相同终态集合只存一份。
- ACK 中行、颜色、分组、合计属于同一权威版本。
- 两个独立客户端最终内容根一致。
- typed write、财务 write、outbox 任一步故障均不留下半次成本。
- 流水多项目例子保持其他项目金额及原始金额。
- 关闭／启用项目人工内容 hash 保持（随 P6 延期，未来批准时验证）。

### 12.3 验证和发布提速

- 每个实施包仅运行对应 focused 检查。
- 已有快速入口 `scripts/check-fast.ps1` 支持TestFiles/SourceFiles，显式Qt/TLS模块逐个独立进程；直接复用，默认十个文件不代表唯一选集。
- Qt／TLS 必须独立的模块继续独立进程；不盲目增加并发。
- 使用已有 JUnit 与进程墙钟记录区分启动、导入、用例执行和收尾时间。
- 本机存在独立的 AppXSvc 提交内存异常；资源异常时不进行性能定标，也不将此作为跳过软件内存修复的理由。
- 代码最终稳定后生成文档一次，运行保留完整 Gate 一次。
- 构建和签名只针对最终候选进行一次，资产按 hash 复用验证，不反复重建同版本包。

### 12.4 数据库和协议切换顺序

1. 新服务端具备旧、新证明及传输读取能力。
2. 在生产等价恢复环境完成迁移、双客户端和回退演练。
3. 发布支持新协议的客户端。
4. 确认完整加载、编辑、来源更新和核算全部达到终端。
5. 切换新写入默认路径。
6. 保留旧协议适配和回退所需对象。
7. 最后按明确引用清单处理历史派生内容。

原计划时 SQL 到 `060`，当前统一非生产集成使用 `086`。已批准P7-c/d将 `ledger_decisions.v1`、付款人工更正及原值保护保存在现有 `business_financial_ledgers.import_context` JSONB中，并沿用同一事务原子落账，无新增数据库迁移。当前服务器拒绝未知协议及不兼容旧命令；P7-b旧服务器缺少已存新决定保护，不能直接作为安全回退候选。混合版本/实际恢复演练仍须绑定明确成品和隔离恢复数据，合同检查不替代该资格。项目启停随P6延期，不预留或执行迁移；不改写已执行迁移。

### 当前P9的恢复边界与待发布步骤

用户已选择2.4.0作为V2功能版本，升级基线为已发布2.3.4。发布工具须验证已安装迁移至060及完整目录身份，仅执行缺失061—086，并读回最终结构、权限、内容根及来源版本围栏；不改写既有SQL。发布配置须明确绑定API和executor的publication/scalar模式，不能遗漏已验证路径的开关。版本选择与本地演练不授予签名、生产迁移或发布权限。

历史 `53b1d1777e2b9343b3bbb14de001ed398f0f23d1` 与当时P9文案候选的服务端相同，但后续Lark身份协议已改变，该记录不再证明当前回退兼容。当前新账本及来源协议须由兼容服务器读取；P7-b及更早不支持已存新决定的服务器不得直接连接并写入当前账本。

本轮已在身份绑定的独立PG15.8容器实际验证当前086/OCC合成账本的dump/restore、110表/序列/schema一致、完整API读回和重放/拒绝保护，并保留测试dump；原有数据库clone/cutback及原子失败合同也复验。它们不是生产数据/生产等价权限拓扑或实际新旧签名客户端和服务器组合演练。

未来获得正式发布授权后的最小恢复步骤：先绑定成品和数据库身份；在独立副本核对备份hash、SQL目录及原始/人工/版本/事件/内容根；按已有保护脚本预检连接、权限、复制状态和clone身份。仅在尚未重新开放写入时可按既有身份保护流程切回升级前clone，保留失败数据库。重新开放写入后必须保留当前数据库，使用已验证兼容的向前修复，不能切回旧clone或直接启动2.3.4服务器；恢复后经真实客户端完成读、编辑、来源和核算读回再开放写入。任何身份、元数据或协议不匹配都停止，不删除新协议记录迁就旧服务器。没有成品与获准真实环境时只记录缺口，不自行部署或另建备份平台。

### 12.5 完成报告必须包含

- 最终分支、提交、tree、dirty 状态和推送结果；
- 十个问题逐项的真实用户入口及业务终端；
- 修复前后实际变更行、财务写项目、SQL、物理写入和传输字节；
- 完整 FLOW 的总行数及完整查询／导出一致性；
- 编辑和 200 行来源更新的端到端实测；
- 两客户端收敛结果；
- 新增存储量、逻辑去重和实际磁盘回收分别统计；
- focused 检查、完整 Gate、文档、迁移和回退结果；
- 尚未解决的具体问题，不得以局部通过代替整体完成。

本计划完成的判据是：**普通编辑只处理实际变化，来源更新只计算真实影响，完整 FLOW 不再产生大量重复查询与对象，所有视角在同一权威结果上及时收敛。**
