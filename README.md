# CostFlow

CostFlow 是一个基于 PyQt6 的桌面应用，用于从飞书（Lark）/ Ramp 拉取成本数据、在本地表格中查看与编辑、并下载相关附件。

本仓库经过一轮增量重构：原先约 14,500 行的单体 `CostFlow.py` 已拆分为分层的 `costflow` 包，`CostFlow.py` 仅作为瘦启动器保留，行为保持不变。

## 运行

```bash
python CostFlow.py
```

或使用模块入口：

```bash
python -m costflow
```

`CostFlow.py` 会先做依赖自举（首次运行自动 `pip install` 缺失的依赖并安装 Playwright 浏览器内核），随后交给 `costflow.app.main_window` 启动界面。

> 完整的开发文档（功能、架构、数据分析逻辑、界面逻辑、测试逻辑、AI 上手指南，以及自动生成的模块清单与符号索引）见 [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) 与 [`docs/SYMBOLS.md`](docs/SYMBOLS.md)。任何 AI 或开发者修改代码都必须遵循 [`AGENTS.md`](AGENTS.md) 的维护约定（含编码行为准则与 CodeGraph/MCP 配置）。

## 开发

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

Push 到 GitHub 时，[`.github/workflows/ci.yml`](.github/workflows/ci.yml) 会跑相同检查。pre-commit 与 CI 的配置在仓库内，换 IDE 或 AI 模型仍然有效。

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
docs/                        DEVELOPMENT.md（完整开发文档）/ SYMBOLS.md（符号索引，自动生成）
inputs/                      用户提供的参考/手动源文件（不入库）：Master Data / Scope / 线上导出文件 ...
data/                        程序生成的运行时数据（不入库）：costflow.db / chrome_profile / logs / downloads / backups / state
AGENTS.md                    跨 AI 的维护约定（工作流、编码行为、CodeGraph/MCP；每次改代码必读）
```

详见 [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) 第 6 节“文件布局”。

## 设计原则

- **依赖方向单向**：`costflow` 不反向 import `CostFlow.py`；启动器只依赖 `costflow`。
- **重依赖收拢**：Playwright / 网络访问只存在于 `costflow/integrations`，且在 `run()` 内惰性导入，导入包本身不需要安装浏览器。
- **`MainWindow` 为瘦外壳**：通过混入 `controllers/` 中的各职责 mixin 组合而成；这是迈向完全组合式 controller 的中间形态，行为与原单体逐一致。
