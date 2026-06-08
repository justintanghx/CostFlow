# CostFlow 架构总览（人读版）

> 本文是给人（和接力的 AI 助手）看的**高层架构地图**。逐符号 / 逐模块的权威细节在自动生成的
> [`SYMBOLS.md`](SYMBOLS.md) 与 [`DEVELOPMENT.md`](DEVELOPMENT.md)（改 `costflow/` 后跑
> `python scripts/gen_docs.py` 刷新）。质量门：`python -m pytest -q`。
> 最近更新：2026-06-07（两层拆分模型 + 四视图字面去重改造落地后）。

---

## 1. 这是什么

CostFlow 是一个 **PyQt6 Windows 桌面程序**，用于建筑工程的成本 / 付款数据分析。它把从飞书
（Lark）、Ramp、Payment Lark 导出的流水，规整、拆分、识别项目 / 供应商，再用多个视角（成本汇总、
项目信息、供应商、合约、科目……）展示和编辑。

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
- **名称是关联核心、编号只是标签（owner 2026-06-07）**：识别 / 汇总一律按「名称」字面值；项目编号 / Vendor ID
  不承担任何关联、可自由编辑。主数据里没有的名称 = 「无法对应」类（展示流程原始名，不自动写入主数据）。

---

## 4. 拆分引擎（split_engine.py）

把每条流程拆成行。`auto_split()` 按四种情况产出**流程行 + 一串平铺的 level=3 拆分科目行**：
- **Case A** 多项目共享单码、**Case B** 项目↔科目一一配对、**Case C** 科目数 mismatch（先合并标红
  `cost_code_count_mismatch` 等用户逐行改）、**Case D** 单项目多科目。
- 收敛规则：单项目且 ≤1 码 → 直接「无需拆分行（level 0）」，不产生流程行。
- 编辑入口（`apply_recognized_projects` / `apply_cost_codes` / `insert_child`）都按叶子级 + 流程行级
  改，产出仍是扁平叶子。`row_id` 规则：拆分科目行 = `{record_id}-L3-{j}`。

求和口径在 `cost_rollup.py`：`leaf_items()`（叶子 = 无子行）是财务求和的**统一入口**，流程行不计入。

---

## 5. 识别（recognition）管线

- **项目识别**：`project_map.py`（ProjectIndex / ProjectResolver，按名字 / 门牌号 / id 匹配；
  `recognize_split_project` 给叶子打 id / state / 快照名）。**冻结原则**：识别一次后冻结，只在
  用户改该行项目名、或主数据保存后对未识别行重识别（`split_engine.rerecognize_unmatched`）。
  母项目规则：`Sxxxx-NN` 子项目归并到 `Sxxxx-00` 父项目。
- **供应商识别**：per-flow，存 `Record.derived` 的 `recognized_vendor_*`。
- **主数据加载**：`master_data_sync.py`（`load_projects_from_db` / `load_vendors_from_db` /
  `resolve_master_indexes`，DB-only）。

---

## 6. 视角（ViewMode）

8 个视角，`toolbar.py` / `app/controllers/analysis.py` 切换：成本汇总 / 项目信息 / 流程 / 合约 /
科目 / 供应商 / 指标 / 费用类别。

- **成本汇总有两条代码路径**：主 = `services/project_views.py` 的 `CostSummaryPresenter`（DB，经
  `grid_controller → build_cost_summary_rows`）；兜底 = `presenter._build_cost_summary_view`
  （split-engine）。两条都按「识别项目名字面值」归桶。
- **项目信息视角（2026-06-07 改）**：= 可编辑的标准项目主数据表，**显示全部行（含子行）**，末列「是否为子行」；
  编号 / 名称 / 子行可编辑（`editing._v2_save_project_master_field` → `cloud_project_master`）。
- **供应商视角（2026-06-07 改）**：主网格走 `presenter._build_supplier_view` —— 仅 4 列（Vendor ID / 收款单位 /
  流程金额 / 流程拆分金额）、**每收款单位一行（无明细）**、可编辑标准供应商主数据。行分三类：① 正常识别（标准供应商，
  含 0 流程也显示）、② 空收款单位、③ 无法对应（展示原始 payee，只读）。按**冻结识别**
  （`Record.derived.recognized_vendor_*`）归桶。流程金额 = 去重流程额、流程拆分金额 = 叶子拆分额。
  `services/analysis_views._build_supplier_view_uncached`（旧式 header+明细）仅供「独立作用域工作台」弹窗 ——
  本应与主视角同一逻辑（历史重复代码，待统一）。
- **合约视角**：`contract_engine.py` + `contracts` / `contract_rows` 表（与已删的「合同台账」
  `cloud_contract_ledger` 是两套独立系统）。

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
5. **安全阀**：用户碰过的行（`is_user_modified`）整条受保护；重导 / 版本升级用 `_DELETE_AUTO_ROWS_SQL`
   只删自动行、跳过含用户行的 record。

---

## 8. 关键文件地图

| 领域 | 文件 |
|---|---|
| 拆分核心 | `costflow/split_engine.py`、`costflow/cost_rollup.py`、`costflow/services/split_cache.py`（缓存版本 `_SPLIT_ALGORITHM_VERSION`）|
| 识别 / 主数据 | `costflow/project_map.py`、`costflow/master_data_sync.py`、`costflow/services/master_data_edit.py`（主数据编辑纯逻辑） |
| 视图渲染 | `costflow/views/presenter.py`、`costflow/views/grid.py` / `grid_columns.py`、`costflow/services/project_views.py` / `analysis_views.py` |
| 主窗 / 控制器 | `costflow/app/main_window.py` + `costflow/app/controllers/`（grid_controller / analysis / editing / filtering / workbook / project_resolution / persistence / refresh）|
| 筛选 | `costflow/services/project_filter_logic.py`、`costflow/app/controllers/project_resolution.py`、`costflow/views/project_filter.py`（候选区=**浮层下拉**：点输入框/列表把 `_candidate_panel` 从内联 `_panel_slot` 移入独立顶层 Tool 窗，高度按屏幕算、不受 ribbon 限制；确认筛选/失焦即收起。ribbon 用 `set_autocollapse_suppressed` 防误收。）|
| 冻结 | `costflow/integrations/legacy_lark_ramp_transformer.py`（VBA 移植，勿改）|

---

## 9. 待办 / 已知问题（2026-06-07，owner 下一阶段）

两层拆分模型 + 四视图字面去重 + 功能删减已落地（全绿）。owner 对当前结果**不满意**，下一阶段将改：
1. **识别结果有错误** —— 项目 / 供应商识别不准，要改识别逻辑 / 规则。
2. **展示数据有问题** —— 某些视图展示的数据不对（具体待 owner 在 app 指出）。
3. **标准项目名称表 / 标准供应商库的逻辑要变** —— owner 会改主数据的组织 / 匹配方式。

> 接手提示：先听 owner 具体指哪个识别错 / 哪个展示错，用真实库（只读）复现定位再改，别盲改；主数据
> 逻辑变动要先问清 owner 的新规则；识别 / 主数据是财务相关，改前用真实案例 TDD。
