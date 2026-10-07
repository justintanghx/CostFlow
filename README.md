# CostFlow

CostFlow 是一个基于 PyQt6 的桌面应用，用于从飞书（Lark）/ Ramp 拉取成本数据、在本地表格中查看与编辑、并下载相关附件。

本仓库经过一轮增量重构：原先约 14,500 行的单体 `CostFlow.py` 已拆分为分层的 `costflow` 包，`CostFlow.py` 仅作为瘦启动器保留，行为保持不变。

## 产品简介（CostFlow_X）

> 创建人：汤怀鑫　|　当前版本：V26
>
> **全过程成本数据整理分析，全视角动态成本展示。**

### 解决的问题

成本数据分散在多个系统与表格中，来源不同、格式各异、口径不一，长期依赖人工反复核对，既易出错，也难以支撑目标成本控制与动态成本跟踪。

CostFlow_X 将各渠道数据自动汇入、对齐并归类，自动完成数万条成本记录的整理与分析。数据进入系统后，可随时从项目、成本科目、供应商、合同等多个维度查看与追踪，超支与偏差清晰可见。系统在数万条记录的规模下保持即时响应，支持多用户协同与离线使用，并内置翻译与 AI 分析能力。

### 核心能力

- **数据归集与识别**：自动汇入多个线上系统导出的流水，并将项目、供应商、成本科目归一至标准库；多级匹配，无法确定的明确标识，已确认的保持稳定。
- **拆分与层级汇总**：单笔跨项目／科目的支出按工天或比例自动拆分，按层级逐级汇总，多种成本口径相互独立、互不重叠，从根本上避免重复计算。
- **多维度分析视角**：成本汇总、成本科目、合同台账、付款时间线、指标分析、供应商、项目信息、预算工作簿、成本报告等十余个视角，基于同一份数据即时重组呈现。
- **接近 Excel 的操作体验**：行列冻结、分组折叠与小计、按类别合并的表头、多条件排序与筛选、全表检索、完整撤销重做；视图切换经预计算优化。
- **预算与报告**：预算文件完整保留原有格式与公式，按内容去重并保存多版本；成本可任一时点留存快照，用于预算执行对比与成本后评估。
- **本地文档智能**：离线识别票据并与系统数据自动核对；运算与核对均由程序完成，模型仅用于识别与语言理解，财务数据始终可追溯，识别全程在本机运行、数据不出网。
- **协作、权限与审计**：账户登录、离线优先同步、冲突提示；权限按角色与项目范围划分；每一处数据变更完整留痕，形成可读的修改记录，数据操作与管理操作分开管理。

完整版本演进见 [`CHANGELOG.md`](CHANGELOG.md)。软件内「软件信息」窗口展示同一份介绍（中英双语，随界面语言切换）。

## 运行

```bash
python CostFlow.py
```

或使用模块入口：

```bash
python -m costflow
```

`CostFlow.py` 会先做依赖自举（首次运行自动 `pip install` 缺失的依赖并安装 Playwright 浏览器内核），随后交给 `costflow.app.main_window` 启动界面。

> 完整开发说明与符号索引见 [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) 和 [`docs/SYMBOLS.md`](docs/SYMBOLS.md)。任何 AI 或开发者修改代码都必须遵循 [`AGENTS.md`](AGENTS.md)；磁盘清理、备份权威与换机规则见 [`docs/STORAGE_LIFECYCLE_RUNBOOK.md`](docs/STORAGE_LIFECYCLE_RUNBOOK.md)。

## 开发

For the current cloud migration, start with the
[source-pinned rebuild route and acceptance checklist](docs/CLOUD_CHAIN_PENDING_20261003.md#migration-acceptance-checklist).
The `docs/cloud-construction-handoff-20261006` branch carries the handoff;
rebuild source is fixed at `b882265acc430ed379bfb044cc3cc3f8bac5f5e0` on
`cloud/unqualified-tat-linux-a-integration-20261006`. Use its locked setup and
doctor, rather than the older runtime files colocated with this docs branch.
The generic developer commands below retain their original scope.

安装开发依赖、启用 git 提交前检查，并运行一键质量门：

```bash
pip install -r requirements-dev.txt
pre-commit install          # 一次性：commit 前自动检查 SYMBOLS.md / §8 是否与代码一致
powershell -File scripts/check.ps1
```

改动了 `costflow/` 下的代码后，需先刷新自动文档再跑质量门：

```bash
python scripts/gen_docs.py  # 更新 docs/SYMBOLS.md 与 DEVELOPMENT.md §8
git add docs/SYMBOLS.md docs/DEVELOPMENT.md
```

`scripts/check.ps1` 依次执行：

1. `compileall`：字节编译 `costflow`、`tests`、`CostFlow.py`
2. `pytest`：完整测试套件（纯逻辑单测 + 无头 Qt 的 `MainWindow` 冒烟测试）
3. `ruff`：对 `tests/` 强制执行 lint 与格式检查
4. `gen_docs --check`：确认自动文档与当前代码一致（过期则失败，需先运行上一条命令）
5. `ruff`（advisory）：报告仓库其余历史 lint 债务

CI runs only for events/branches selected by the
[source-pinned workflow](https://github.com/justintanghx/CostFlow/blob/b882265acc430ed379bfb044cc3cc3f8bac5f5e0/.github/workflows/ci.yml).
Publication of this docs branch does not match its push filters. The retained
pre-commit and CI configuration remain in Git.

测试默认以无头模式运行（`QT_QPA_PLATFORM=offscreen`，在 `tests/conftest.py` 中设置），并对 Playwright / 网络 / xlwings / keyring 做 mock，因此不会真正打开浏览器或访问网络。

## 目录结构

```
CostFlow.py                  瘦启动器：依赖自举 + 调用 costflow.app.main_window.main()
costflow/                    应用代码包
  assets/                    内置静态资源（logo.png）
  app/                       外壳：bootstrap / main_window / legacy_adapter
    controllers/             按职责拆分的 MainWindow mixin
  integrations/              浏览器自动化（Playwright，惰性导入）
  workers/                   轻量 QThread 壳（加载/拆分/AI/翻译/重算等）
  views/                     PyQt 控件、对话框、表格 presenter
  services/                  服务层（缓存/AI/翻译/云同步/本地保存等）
  *.py                       领域与基础模块（loader / schema / paths / split_engine / ...）
  __main__.py                python -m costflow 入口
tests/                       pytest 测试套件（含 conftest fixtures）
scripts/                     check.ps1（质量门）/ gen_docs.py（文档生成）/ audit_code.py
docs/                        DEVELOPMENT.md（开发文档）/ SYMBOLS.md（自动索引）/ STORAGE_LIFECYCLE_RUNBOOK.md（存储与换机）
inputs/                      用户提供的参考/手动源文件（不入库）：Master Data / Scope / 线上导出文件 ...
data/                        程序生成的运行时数据（不入库）：costflow.db / chrome_profile / logs / downloads / backups / state
AGENTS.md                    精简维护契约（边界、安全、验证、资源生命周期；每次改代码必读）
```

详见 [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) 第 6 节“文件布局”。

## 设计原则

- **依赖方向单向**：`costflow` 不反向 import `CostFlow.py`；启动器只依赖 `costflow`。
- **重依赖收拢**：Playwright / 网络访问只存在于 `costflow/integrations`，且在 `run()` 内惰性导入，导入包本身不需要安装浏览器。
- **`MainWindow` 为瘦外壳**：通过混入 `controllers/` 中的各职责 mixin 组合而成；这是迈向完全组合式 controller 的中间形态，行为与原单体逐一致。
