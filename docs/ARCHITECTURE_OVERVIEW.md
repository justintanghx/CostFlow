# CostFlow 架构总览（人读版）

> 本文是给人（和接力的 AI 助手）看的**高层架构地图**。逐符号 / 逐模块的权威细节在自动生成的
> [`SYMBOLS.md`](SYMBOLS.md) 与 [`DEVELOPMENT.md`](DEVELOPMENT.md)（改 `costflow/` 后跑
> `python scripts/gen_docs.py` 刷新）。质量门：`python -m pytest -q`。
> 最近更新：2026-06-17（新增「无流程成本」视角 = 手动录入没走 Lark/Ramp 流程的费用、合成虚拟流程计入动态成本）。

---

## 1. 这是什么

CostFlow 是一个 **PyQt6 Windows 桌面程序**，用于建筑工程的成本 / 付款数据分析。它把从飞书
（Lark）、Ramp、Payment Lark 导出的流水，规整、拆分、识别项目 / 供应商，再用多个视角（成本汇总、
项目信息、供应商、合约、科目……）展示和编辑。除线上流程外，用户还可在「**无流程成本**」视角手动
录入没走流程、但确实发生的费用（合成虚拟流程一并计入动态成本，见 §6）。

发行形态是「带库 exe」——数据存在随程序分发的 SQLite 库里，正常不会为空。

---

## 2. 数据流（端到端）

```
源文件 (Lark / Ramp / Payment Lark 的 xlsx/zip)
  │
  ▼  integrations/legacy_lark_ramp_transformer.py   ← 【FROZEN 冻结】VBA 移植，16 列规整 + 抽门牌号/项目名
  ▼  integrations/source_ingestion.py               ← 导入到 SQLite flow_transactions 表
  │
  ▼  split_engine.py                                ← 把每条流程「拆分」成行（见 §4）
  ▼  services/split_cache.py                        ← 拆分结果落 split_rows 表 + 缓存版本控制
  │
  ▼  views/presenter.py + services/project_views.py / analysis_views.py   ← 按视角聚合成 GridRow
  ▼  views/grid.py                                  ← PyQt 表格渲染 / 编辑
```

> ⚠️ `legacy_lark_ramp_transformer.py` 是**冻结文件**（见 `AGENTS.md`），只在 owner 明确批准下才改。

**真实库**：`data/costflow.db`（~77MB，约 26435 条 flow_transactions）。**诊断手法**（很有效）：直接
只读查库——
```python
import sqlite3
con = sqlite3.connect("file:data/costflow.db?mode=ro", uri=True)
# record_id = schema.record_id_for_key('speed_lark:request:<编号>')  → 查 split_rows
```
看某条流程的真实结构（level / project_name / cost_code / split_amount / recognized_project_id），
`split_cache_meta.fingerprint` 看缓存版本。**改财务相关逻辑前，先用 owner 的真实案例在库里复现。**

---

## 3. 数据模型（核心表）

### flow_transactions —— 每条「流程」（一笔业务 / 付款）
- `record_id`：`schema.record_id_for_key(record_key)` 的 SHA-1 哈希，record_key 形如
  `speed_lark:request:<编号>`。
- **流程描述三列**（详见记忆 `data-model-columns`）：`desc_project` / `desc_reason` /
  `desc_details` = app 里的【归属】/【原因】/【明细】。**每个项目的金额可能落在这三列的任意一列。**
- `sw_project_addr`：流程项目名称——**冻结转换器抽好的权威干净项目名列**，多项目用 `|` 分隔。
- `sw_cost_code`（Cost Code）、`amount`（流程金额）、`flow_split_amount`（每分项金额）、`payee`（收款单位）。
- `recognized_project_*` / `recognized_vendor_*`：识别结果（存在 `Record.derived`，供应商识别是 per-flow）。

### split_rows —— 每条流程拆出的行（★两层模型）
| level | 行类型 | 取数？ |
|---|---|---|
| **0** | 无需拆分行 | ✅ 是叶子，取数 |
| **1** | 流程行（汇总） | ❌ **绝不取数**（取了会金额翻倍）|
| **3** | 拆分科目行 | ✅ 叶子，取数 |
| 2 | （遗留）拆分项目行 | v12 起不再产生 |

- **取数叶子 = 没有子行的行 = level 0 / 3。** 每条拆分科目行 = 完整的「项目名 + 成本码 + 金额 +
  项目识别」，永远是叶子；流程行只作合计。
- `recognized_project_id`（冻结的主数据 id）/ `recognized_project_state`（confirmed / suggested /
  ambiguous / unmatched / user）/ `recognized_project_name`（快照名）。识别落在叶子自身。
- `is_user_modified`：**安全阀**——用户碰过的行整条受保护，重导 / 版本升级不会覆盖它。

### 主数据
- `cloud_project_master`（标准项目表，~377 行）、`cloud_vendor_master`（标准供应商库，~884 行）。
  **以 DB 为准**（不再从 xlsx 启动播种）。
- **「子行」概念**：`raw_json.parent_id` 非空，或编号形如 `Sxxxx-NN`（NN≠00，
  `project_map.derive_parent_id` / `ID_CHILD_PATTERN`）可派生父项目 → 子行（不参与识别 / 视图排列）。
- **主数据编辑（2026-06-07 改）**：原 `views/master_data_dialog.py` 弹窗已删；标准项目改在**项目信息视角**、
  标准供应商改在**供应商视角**内联编辑（工具栏「新增行 / 删除选中行 / 从 Excel 导入」+ 双击改名 / 标记子行）。
  纯逻辑在 `services/master_data_edit.py`（**名称强唯一**）；改后经 `analysis._v2_after_master_data_changed`
  标脏 + 重识别 + 刷新。
- **编号解耦后的主数据身份（owner 2026-07-03）**：`cloud_project_master.project_id` /
  `cloud_vendor_master.vendor_id` 是**隐藏 technical UID**；`project_number` /
  `vendor_number` 才是界面可编辑的展示编号。识别 / 汇总 / 预算 / 付款 / 指标 / 筛选 / 同步归属
  一律按「项目名称 / 供应商或收款单位名称」维持业务实体，编号不参与关联。改编号只更新 master 字段，
  不触发重识别、历史归属迁移、旧 UID soft delete 或 tombstone。主数据里没有的名称 = 「无法对应」类
  （展示流程原始名，不自动写入主数据）。

### 科目释义字典 + 项目预算工作簿（2026-06-08 新增；M1–M6 + 汇总表排序筛选 已完成）
- `cloud_cost_code_dict` —— **可编辑的成本科目字典（科目释义）**，5 列 code/description/desc_zh/scope_en/scope_zh。
  取代以前只读 xlsx 载入：首次从《Explanation of Scope 中英文.xlsx》播种（`cost_code.seed_dict_if_empty`），
  之后 **DB 为唯一来源**（`cost_code.load_cost_codes_from_db` → `CostCodeIndex`，形状不变所以下游无感）。
  `CostCodeDictDAO`（list/upsert/soft_delete/seed_from_index/merge_import，导入保护 `source='manual'` 行）。
- `cloud_project_budget_versions` / `cloud_project_budget_tabs` —— **按项目的预算版本快照 + 标签**
  （`ProjectBudgetVersionDAO`）。一个项目一个标签，每次导入产生一个版本（`is_current` 标当前、旧版进历史，
  软删可恢复）；`snapshot_json` 存**整张原表富快照**（值 + 单元格底色/加粗/对齐/数字格式 + 合并 + 列宽 + 冻结 +
  大纲），足以 1:1 重渲染历史版本。**内容指纹去重**：同项目重导内容相同→不另存版本（`raw_json.content_hash`）。
  已测的 Phase-7 `cloud_budget_*`（规范化行，未接 UI）保持不动。

---

## 4. 拆分引擎（split_engine.py）

把每条流程拆成行。`auto_split()` 按四种情况产出**流程行 + 一串平铺的 level=3 拆分科目行**：
- **Case A** 多项目共享单码、**Case B** 项目↔科目一一配对、**Case C** 科目数 mismatch（先合并标红
  `cost_code_count_mismatch` 等用户逐行改）、**Case D** 单项目多科目。
- 收敛规则：单项目且 ≤1 码 → 直接「无需拆分行（level 0）」，不产生流程行。
- 编辑入口（`apply_recognized_projects` / `apply_cost_codes` / `insert_child`）都按叶子级 + 流程行级
  改，产出仍是扁平叶子。`row_id` 规则：拆分科目行 = `{record_id}-L3-{j}`。

求和口径在 `cost_rollup.py`：`leaf_items()`（叶子 = 无子行）是**行级**财务求和的统一入口，流程行不计入。
**Cost Code 层级求和**（owner 2026-06-12 修严重 bug 后统一）走 `code_ancestors()` + `hierarchy_rollup()`：
一级 = Σ二级 = Σ三级、三级 = 自己的取数行（拆分行 + 无需拆分行）、直接挂在父级（一/二级）的数据也算进
该级；**各成本列**（流程金额/识别拆分/合同金额/已发生/待发生/动态）独立纯求和、互不重叠。**预算不参与
层级汇总**（按 cost code 并排展示）；算预算「合计」时用 `budget_leaf_codes()` 去重（段小计预算不与明细
翻倍）。科目 / 费用类别 / 付款 / 指标 / 成本报告 / 各视角合计行全部复用此口径——杜绝早期两 bug：
`_rollup_cost_code_keys` 让三级返回整段（过算）、`subject_amounts_by_code` 只算叶子跳过父级（漏算）。

**owner 2026-06-26（560 报障）「待发生 / 预算超支 / 预算结余」三列改「二级行算·一级汇总二级·三级空白」**
（退役上一轮的「叶子(三级)各自算 → 父级 Σ 叶子」—— 真实库实测对「已发生挂二级、预算挂三级(或反之)」
的科目算错：虚高待发生、漏报超支；同一二级下「超支的三级」与「省钱的三级」各算各不对冲）：
- **核心函数** `cost_rollup.three_cols_by_level(rolled_incurred, rolled_budget, ...)`（退役
  `rollup_three_cols_from_leaves`）：输入为**已卷好(rolled, 与界面逐行显示同口径)** 的每码预算/已发生,
  只做层级逻辑、不再内部卷动（杜绝「待发生 ≠ 显示预算 − 显示已发生」错位）。
  - **二级**：`compute_three_cols(已发生, 预算, override)` —— 待发生 = 预算 − 已发生（严格 >，否则空）；
    动态 = 已发生 + (待发生 or 0)；超支 = 动态 − 预算（严格 >）；结余 = 预算 − 动态（严格 >）。无预算护栏。
  - **三级 / 非标准码**：待发生 / 超支 / 结余 恒空白；动态 = 该行已发生。三级行待发生**只读**
    （`GridRow.readonly_override`）。
  - **一级**：三列 = Σ 其下二级（`sum_three_cols` None-aware）；动态 = 已发生(L1) + 待发生_L1。
    **Bug1**：预算直接写在父级行(二级)时，二级行直接 `预算 − 已发生` 算（旧叶子模型错为 0）。
- **结余正常空白**：待发生自动填到预算 → 动态 = 预算 → 结余 = 0；只有**手改待发生压小**才出结余
  （与 560 表结余列全 0 吻合，是 owner 公式的必然结果）。
- **合计行（Footer）**：科目 = Σ 二级（`__footer_own` 仅二级承载，被一级 override 清空的二级不计）；
  费用类别 = Σ **类别行**（每类 `compute_three_cols` 按类预算/类已发生算，费用类别跨二级边界故按类聚合，
  其总额与按二级汇总的科目合计因分组不同可能不等 —— owner 接受的分组不可加性）。
- **三态切换**（待发生可编辑层 = 二级 + 一级，三级只读）：改二级 → 一级回归 Σ 二级；改一级 →
  其下二级三列清空。`CostCodeOverrideService.set_leaf/set_parent` 按 **level** 路由（一级 set_parent /
  二级 set_leaf）。持久层：表 `cloud_cost_code_overrides`（上一轮已建，本轮不动 schema）。
- **实时父级求和（Bug6）**：`GridModel.patch_cells` 乐观更新 —— 改二级待发生后父级一级瞬间 Σ；
  随后异步 `build_rows` 用同一公式重算覆盖（值一致不闪）。
- **状态栏待发生（Bug7）**：科目/费用类别视角「当前展示」直接取**已算好的合计行**（Σ二级），
  不再用 CostSummaryPresenter 项目总额 `max(0, 总预算 − 总已发生)`（整体超支项目会被夹成 0=560 根因）。
  跨项目「成本汇总」grid 的待发生列仍沿用既有项目总额口径（非本批回归，待后续按二级口径重算）。
- **全软件统一**：跨视角(付款/快照/报告/费用类别) 从 `subject_amounts_by_code` 取层级口径 display 字段
  + 新增 `dynamic_display`；`subject_amounts_by_code` 纳入有 rolled 三列的二级父级（Framing 类待发生不丢）。
  报告 `total_dynamic` 取快照 totals、`aggregate_by_l1` = Σ二级、`large_deviation_rows` 仅二级超支。

---

## 5. 识别（recognition）管线

- **项目识别**：`project_map.py`（ProjectIndex / ProjectResolver，以名字 / 门牌号匹配为主；
  `project_id` 只是隐藏技术键，`project_number` 不再作为识别键；`recognize_split_project`
  给叶子打 id / state / 快照名）。**冻结原则**：识别一次后冻结，只在
  用户改该行项目名、或主数据保存后对未识别行重识别（`split_engine.rerecognize_unmatched`）。
  母项目规则：`Sxxxx-NN` 子项目归并到 `Sxxxx-00` 父项目。
- **供应商识别**：per-flow，存 `Record.derived` 的 `recognized_vendor_*`。
- **主数据加载**：`master_data_sync.py`（`load_projects_from_db` / `load_vendors_from_db` /
  `resolve_master_indexes`，DB-only）。

---

## 6. 视角（ViewMode）

视角（`ViewMode` 枚举，`toolbar.py` / `app/controllers/analysis.py` 切换）：成本汇总 / 项目信息 / 流程 /
科目 / 供应商 / 指标 / 费用类别 / 科目释义字典 / 项目预算 / **合同台账** / **无流程成本** / 工人名单 / 付款 / 成本报告
（大改造 II/III 陆续新增；旧「合约」已被「合同台账」`cloud_contract_ledger` 取代）。

- **科目视角（COST_CODE，2026-06-12 整体重做）**：`presenter._build_cost_code_view`。顶部 **5 大类合并表头**
  （成本科目 / 预算 / 动态成本 / 付款信息 / 流程信息）—— 仅本视角在 `grid_columns.visible_columns(COST_CODE)`
  按 `COST_CODE_LAYOUT` 用 `dataclasses.replace` 把列 remap 到 4/5 个 super-group（别视角零变化）。Cost Code 列
  画 **L1/L2/L3 缩进树**（行带 `cost_code_level`，主网格 `OutlineHeader` 左侧 +/- 折叠，`display` 态缩进）；
  **预算/动态成本纵向合并单元格**跨该码的多行流程（`shared_columns` + `span_overrides`）；**预算明细**多条时
  做成默认收起的可展开子节（`GridRow.default_collapsed`）。金额走上面的层级求和口径。
- **成本汇总有两条代码路径**：主 = `services/project_views.py` 的 `CostSummaryPresenter`（DB，经
  `grid_controller → build_cost_summary_rows`）；兜底 = `presenter._build_cost_summary_view`
  （split-engine）。两条都按「识别项目名字面值」归桶。
- **项目信息视角（2026-06-07 改）**：= 可编辑的标准项目主数据表，**显示全部行（含子行）**，末列「是否为子行」；
  编号 / 名称 / 子行可编辑（`editing._v2_save_project_master_field` → `cloud_project_master`）。
- **供应商视角（2026-06-07 改）**：主网格走 `presenter._build_supplier_view` —— 仅 4 列（显示编号
  `vendor_number` / 收款单位 / 流程金额 / 流程拆分金额），隐藏 `vendor_id` 继续作为稳定技术键；
  **每收款单位一行（无明细）**、可编辑标准供应商主数据。行分三类：① 正常识别（标准供应商，
  含 0 流程也显示）、② 空收款单位、③ 无法对应（展示原始 payee，只读）。按**冻结识别**
  （`Record.derived.recognized_vendor_*`）归桶。流程金额 = 去重流程额、流程拆分金额 = 叶子拆分额。
  `services/analysis_views._build_supplier_view_uncached`（旧式 header+明细）仅供「独立作用域工作台」弹窗 ——
  本应与主视角同一逻辑（历史重复代码，待统一）。
- **无流程成本视角（OFF_PROCESS_COST，2026-06-17 新增；位于「合同台账」右侧）**：= 可编辑表
  `cloud_off_process_cost`（`OffProcessCostDAO`，schema v27），录入**没走 Lark/Ramp 流程、但确实发生**的费用
  （项目 / 费用所属 Cost Code / 收款单位 用与科目视角识别格同款下拉单选；金额 / 事项 / 描述 / 8 位支付时间 /
  是否计入动态[默认是]）。`presenter.build_off_process_rows` 渲染（含末尾空白新增行）；增删行 + 单元格编辑
  + Excel 用户选列匹配导入（`analysis._v2_import_off_process_cost` + `ColumnMappingDialog`），全程接修改记录 /
  云端同步 / 权限。**关键机制**：`services/off_process_cost.build_off_process_synthetics` 把每行合成**一条虚拟流程
  Record + 一条 level-0 叶子 SplitRow**（`record_key="OFFPROC:"+id`，`recognized_*` 直接赋值绕过模糊识别，
  带 `is_off_process` 标记）；控制器 `_v2_inject_off_process` 在刷新前注入引擎 + records → **科目 / 供应商 /
  费用类别 / 工人**（内存 flat 路径）与**付款**（`aggregate_monthly_payments` 的 `off_process_rows` 参，按支付时间
  分月）都计入动态成本。只注入「计入动态=是」的行（改否即从五视角全不计、仍在本表可改回）。**护栏**：合成行
  **不进流程视角、不参与合同匹配、绝不持久化到 `split_rows`**（每次从 DAO 重建 → 删行即各视角自动消失，
  split 缓存版本 bump 不丢）。
- **科目释义视角（2026-06-08 新增）**：= `cloud_cost_code_dict` 的可编辑表（5 列），放「费用类别」右侧、走单 Grid。
  行内改 / 新增行 / 删除行 / Excel 合并导入（`editing._v2_save_cost_code_dict_field`、
  `analysis._v2_dict_add_row` / `_v2_dict_delete_selected` / `_v2_import_scope_file`）。**全局唯一**科目字典。
- **项目预算视角（2026-06-08 新增；M3–M6 + 汇总表排序筛选 已完成）**：= Excel 式多标签**工作簿**，放「项目信息」
  右侧、用 `QStackedWidget` 承载（page0=普通 Grid，page1=`ProjectBudgetWorkbookWidget`，**不走单 Grid**）。第一个
  标签 = 预算汇总表，其余每项目一标签 = 该项目当前版本预算（`views/budget_sheet.py`，**尽量 1:1 还原原 Excel**：
  全部行 + 颜色/加粗/对齐/数字格式/合并/列宽 + 最左两列 = 识别的「科目释义Cost Code 空格 Description」+ 中文描述）。
  导入流程：多文件 → `services/project_budget_workbook.scan_budget_files`（openpyxl 读全表 + 无依赖**公式计算器**算
  无缓存公式 + `detect_budget_header` 找表头[可第7/9行] + 按 sheet 名 / 文件名匹配项目）→ `BudgetProjectMatchDialog`
  （顶部**搜索栏**按文件/工作表/项目定位行[仅显示过滤、不改导入范围]；每行「匹配项目」= `ProjectPickerButton`，点击弹
  「识别项目名称」单元格**同款 `FilterDropdownEditor`**[搜索框+单选宽列表]，选中即定并自动勾选该行「导入」（勾=导入、
  不勾=不导入；有匹配建议默认勾上）；重复项目自动只留最后、全部导入/全部不导入）→ `build_version_payload`（按字典识别 Cost Code、省略码继承上一行
  并合并识别列、汇总行金额）→ `ProjectBudgetVersionDAO.add_version`（内容指纹去重 + 当前/历史翻转）。footer
  「分项合计核对」= 按一级科目（aa-00-0000）汇总，避开小计重复。**冻结表头**（冻结到检测表头行，封顶 12 行；不照搬
  文件 freeze_panes 的过大值；双视图同步列宽 / 横向滚动）+ **大纲折叠 +/-**（点行号 `_toggle_group`）已实现。
  - **单表编辑（M5）**：所有数据单元格可改 → 即时 `update_current` 存当前版本（不新建版本）；col0 Cost Code 下拉
    （`CostCodeComboDelegate`，字典搜索）手动改/清识别并置 `override`（不被重算覆盖）；改 Cost Code/名称/描述 列或
    列标签 → `recompute_recognition` 重跑识别（保留继承/合并）；**汇总行手选** = 行号右键「设为/取消 汇总行」（整行
    金色高亮、权威金额随之更新；左键仍是折叠分组，互不冲突）；**列标签确认行** = 表上方一行下拉（每原始列选业务含义，
    字段唯一），与数据列宽 / 横向滚动同步。
  - **版本历史 + 标签管理（M6）**：汇总表「查看版本」/ 标签右键「查看版本历史」→ `BudgetVersionHistoryDialog`
    （列出各版本时间/用户/金额/来源/当前，双击只读渲染那一版）；标签右键 软删除（`soft_delete_tab`，可经工具栏
    「已删标签…」`restore_tab` 恢复）/ 重挂到其它项目（`rename_tab`，owner #9 重命名=重匹配；**安全策略**：仅允许
    重挂到「尚无预算」的项目，目标已有预算则拒绝+提示，避免破坏性合并）。
  - **预算汇总表（M6 + #4 排序筛选）**：`QTableView + QStandardItemModel + _SummaryFilterProxy`，9 列（项目信息
    7 列 + 预算金额 + 版本入口），列出全部项目；点表头排序（层数/面积/预算金额按**数值**排序）；上方筛选条 = 搜索 +
    项目类型 + 成本经办人 + 预算有无；点项目名跳转该标签、点「查看版本」开历史。
  - **注**：排序/筛选只加在**预算汇总表**；项目预算*单表*是「完全还原原 Excel 布局」的保真视图（含小计/分节），
    对它行排序会打乱层级，故不加（与「完全一模一样」要求一致）。

---

## 7. 关键不变量（改代码必须守）

1. **取数只用叶子（level 0/3），流程行（level 1）绝不计入求和** —— 否则金额翻倍。
2. **字面去重铁律**（owner 2026-06-07）：项目筛选 / 成本汇总 / 供应商 按「识别项目名称 / 识别收款
   单位」列的**字面值**去重；非标准名（如 `8172`）各自成一行，**禁止合成桶 / 合并桶**；空值自成一组；
   三处共用同一去重 key。
3. **紫色铁律**：紫（`USER_MODIFIED` #E1BEE7）永远且只表示「用户改过本单元格」；识别空 = 灰、识别
   误 / 多义 = 黄，是识别质量色。同格优先级：复核红 > 用户改紫 > 识别空灰 > 识别误黄 > 行层级底色
   （定义在 `ui_colors.py`）。
4. **稳定性**：所有界面 / 视角 / 窗口显示同一套数据（金额、行对得上）；已算好的拆分 / 识别一旦生成
   就稳定，不因主数据变化 / 重导自动重算，只在用户显式操作（删行 / 插行 / 改单元格）时变。
5. **安全阀**：在重导 / 版本升级清理自动行时，用户碰过的行（`is_user_modified`）整条受保护；`_DELETE_AUTO_ROWS_SQL`
   只删自动行、跳过含用户行的 record。同步下行不再把 `is_user_modified` 当 dirty 保护位，改由 `sync_dirty/server_updated_at` 判断本地草稿。**唯独 Cost Code「向合同对齐」的冻结判据是 `recognized_cost_code_state=='user'`（用户**显式**改过此码），而非整行 `is_user_modified`** —— 否则因改别字段而冻结的行其 auto 码停在与合同不同的兄弟码上，承诺与实付落两键被 `max` 各算一次＝双计（`split_engine._align_to_contract` / `re_recognize_flows`）。
6. **已发生口径（显性所算）**：某码没合同没流程 → 已发生＝0。`cost_rollup.contract_incurred_amount` 的承诺口径＝每码 `max(已签合同承诺, 该码实付)` ＋ 无合同付款；**无承诺码用实付净额本身（含退款负数，绝不 `max(0,…)` 夹 0）**。承诺落**台账登记码**（不按承包方式/名称偷偷换码）；流程经对齐归到同一登记码，故取大不双计。合同台账去重（`_dedup_ledger_contracts`）按（规范项目名,合同名,供应商,金额）签名，**决胜偏好留有真实明细码的完整份**（不留空壳孪生）。
7. **同步「绝不静默丢」**：云端当前版本是同步后的显示权威；服务器 OCC（`revision` 单调＋服务器拒 `new<=old`）拒掉旧写后，客户端立即采用云端行、退休旧 pending，并把本机草稿写进冲突收件箱。只有用户显式点击「用我的覆盖云端」才会基于当前云端版本生成新写入；没有 pending 队列项的旧本地缓存不再用本地时间戳或旧 `is_user_modified` 标记阻挡云端，而是直接采用云端行以保证各机显示收敛；`split_rows` 暂按云端 `updated_at` 权威（不挂 OCC，`_WALL_CLOCK_ONLY_TABLES`）；所有 pull 按主键**全序分页**（防 PostgREST >1000 行静默截断）＋失败行不让水位线越过；硬删 / 改主键一律补 `is_deleted=1` tombstone（别机零孤儿）。源数据不再由后台扫描本地 `flow_transactions` 整批发布；只有显式用户导入/刷新可以通过 `SourceChangeService` 生成 `cloud_source_rows` 行级 delta。
8. **机器校验不变量防线 `tests/test_invariants.py`**：上面这些不变量钉成 CI 测试（OCC 白名单＝＝握手镜像表、去重 iff 四元组、合并留完整份、已发生每码 `max` 口径、退款不夹 0、对齐前提）。**改这些逻辑若动了不变量，构建即红灯** —— 错误类别无法被悄悄重新引入。多轮对抗式审计（默认证伪＋辩护复核）的产物。

---

Cloud-ready sync note (2026-07-03): production PostgreSQL now has
`cloud_source_rows` with RLS and OCC. Desktop clients enable the row-delta lane
per-machine through local setting `sync.source_row_delta_enabled=1` (or the
emergency `COSTFLOW_SOURCE_ROW_DELTA_SYNC=1` override). `cloud_source_batches`
is now production read-only fallback for desktop clients; whole-source writes are
kept behind service-role maintenance. Business writes attach `ChangeEnvelope`
metadata in `sync_queue` through explicit services or the `SyncQueueDAO`
fallback; existing local mirror writes and UI behavior are unchanged.
Local rescue requests use `cloud_rescue_requests`: a user submits a selected
project package, the row syncs like any mirror entity, and admin approval applies
the package locally before re-enqueueing accepted business rows through the
standard `ChangeEnvelope`/`sync_queue` path.

## 8. 关键文件地图

| 领域 | 文件 |
|---|---|
| 拆分核心 | `costflow/split_engine.py`、`costflow/cost_rollup.py`、`costflow/services/split_cache.py`（缓存版本 `_SPLIT_ALGORITHM_VERSION`）|
| 识别 / 主数据 | `costflow/project_map.py`、`costflow/master_data_sync.py`、`costflow/services/master_data_edit.py`（主数据编辑纯逻辑） |
| 视图渲染 | `costflow/views/presenter.py`、`costflow/views/grid.py` / `grid_columns.py`、`costflow/services/project_views.py` / `analysis_views.py` |
| 主窗 / 控制器 | `costflow/app/main_window.py` + `costflow/app/controllers/`（grid_controller / analysis / editing / filtering / workbook / project_resolution / persistence / refresh）|
| 筛选 | `costflow/services/project_filter_logic.py`、`costflow/app/controllers/project_resolution.py`、`costflow/views/project_filter.py`（候选区=**浮层下拉**：点输入框/列表把 `_candidate_panel` 从内联 `_panel_slot` 移入独立顶层 Tool 窗，高度按屏幕算、不受 ribbon 限制；确认筛选/失焦即收起。ribbon 用 `set_autocollapse_suppressed` 防误收。）|
| 冻结 | `costflow/integrations/legacy_lark_ramp_transformer.py`（VBA 移植，勿改）|
| 同步 | `costflow/services/sync_engine.py`（镜像 push/pull＋OCC 握手）、`cloud.py`（Lane A cell_state＋传输分页）、`reconcile.py`（内容对账）、`outbox_triggers.py`（发件箱触发器）、`source_sync.py`（旧 source batch 下行兼容）、`source_change_service.py`（显式源行 delta）、`audit_sync.py`（审计车道）；服务器 SQL 在 `admin_service/sync_hardening.sql` 与 `admin_service/source_sync.sql`。空转预检只裁剪镜像表 pull，Lane A cell_state、源数据下行、审计车道继续执行；源数据上行必须来自真实用户导入/刷新，不再由后台本地缓存差异触发。 |
| 不变量防线 | `tests/test_invariants.py`（重算/同步关键不变量的 CI 守卫，见第 7 节）|
| 科目释义 / 项目预算 | `costflow/cost_code.py`（DB 字典载入 / 播种）、`costflow/services/budget_recognition.py`（识别）、`costflow/services/project_budget_workbook.py`（读表 + 公式计算器 + 扫描 + 版本载荷 + 分项合计）、`costflow/views/budget_workbook.py` + `budget_sheet.py`（工作簿 / Excel 保真渲染）；DAO 在 `db.py`（`CostCodeDictDAO` / `ProjectBudgetVersionDAO`，schema v17）|

---

## 9. 待办 / 已知问题（2026-06-07，owner 下一阶段）

两层拆分模型 + 四视图字面去重 + 功能删减已落地（全绿）。owner 对当前结果**不满意**，下一阶段将改：
1. **识别结果有错误** —— 项目 / 供应商识别不准，要改识别逻辑 / 规则。
2. **展示数据有问题** —— 某些视图展示的数据不对（具体待 owner 在 app 指出）。
3. **标准项目名称表 / 标准供应商库的逻辑要变** —— owner 会改主数据的组织 / 匹配方式。

> 接手提示：先听 owner 具体指哪个识别错 / 哪个展示错，用真实库（只读）复现定位再改，别盲改；主数据
> 逻辑变动要先问清 owner 的新规则；识别 / 主数据是财务相关，改前用真实案例 TDD。

### 进展（2026-06-09）：科目释义 + 项目预算 大改造（M1–M6 + 汇总表排序筛选 全部完成）

owner 的「下一阶段」已落地（见 §3 / §6）：
- **科目释义字典**：完成 —— DB 化 + 可编辑视角 + Excel 合并导入（保护手动行）+ 改后重建 index/引擎/缓存。
- **项目预算工作簿**：完成 —— 多文件导入 + 项目匹配确认（可搜索下拉 / 重复自动只留最后 / 全选）+ Excel 保真
  展示（颜色/加粗/合并/列宽/全行 + 识别两列）+ 公式计算器（补无缓存公式）+ 内容指纹版本去重 + 分项合计核对 +
  冻结表头 + 大纲折叠 +/-。
- **单表编辑（M5）**：完成 —— 全单元格可改即存当前版本、Cost Code 下拉手动改写(override 粘性)、改源列/列标签
  即时重识别、汇总行行号右键手选、列标签确认行（字段唯一、与列宽/横滚同步）。
- **版本历史 + 标签管理（M6）**：完成 —— `BudgetVersionHistoryDialog`（双击只读看某版本）、标签软删/恢复、
  重挂到其它项目（仅限尚无预算的目标，安全无破坏）。
- **预算汇总表排序/筛选（#4）**：完成 —— `QTableView+QSortFilterProxyModel`，表头数值排序 + 搜索/类型/经办人/
  预算有无 筛选。（项目预算*单表*保持 Excel 保真、不加行排序，见 §6 注。）
- 计划文件 `~/.claude/plans/1-cost-code-description-...-bubbly-gem.md`；分支 `claude/objective-heisenberg-bd01d5`，
  470 测试全绿、ruff 新文件零告警（db.py 新增 DAO 沿用该文件既有旧式类型注解风格）、**未提交**（owner 按阶段
  验收后再提交）。铁律不变：冻结转换器不改、叶子级求和、字面去重、紫色铁律。
