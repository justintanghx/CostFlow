# 本地 AI 安装与使用指南（CostFlow 大改造 III · F 批）

> 纯本地、全离线运行。所有文档与数据**不出本机**，不联网、不上传。首次运行较慢属正常（owner 决策：纯本地慢点没关系）。

## 一、它能做什么

- **识别文档**：把发票 / 小票 / 合同 / 扫描件里的金额、供应商、日期等抽成结构化数据。
- **识别复核**：对软件没识别准的 Cost Code / 收款单位做二次复核。
- **软件内对话框**：对已经整理好的成本数据问答（例如「560 项目动态成本超预算的科目有哪些？」）。

**铁律：算术由软件代码做，AI 只负责"看懂文字、组织语言"。** 每张发票的小计/合计都由代码重新核对，对不上会标「待人工复核」，不会盲信模型的数字。

## 二、安装步骤（一次性，约 10 分钟 + 下载模型）

1. **装 Ollama**（本地大模型运行器）
   - 打开 <https://ollama.com>，下载 Windows 版安装包并安装。
   - 安装后 Ollama 会在后台运行（任务栏有图标），默认地址 `http://localhost:11434`。

2. **拉取本地大脑模型**（Phi-4 系列，多模态=能看图）
   - 打开「命令提示符 / PowerShell」，运行：
     ```
     ollama pull phi4
     ```
   - 模型约数 GB，仅首次下载。若机器显存吃紧（本机 GTX1050 4G），可改用更小的：
     ```
     ollama pull phi4-mini
     ```
     然后在软件「设置 → 本地 AI」里把模型名改成 `phi4-mini`。

3. **回到 CostFlow**
   - 「设置 → 本地 AI」→ 填地址（默认 `http://localhost:11434`）和模型名（如 `phi4`）→ 点「检测」。
   - 显示「✅ 已连接，已安装模型：…」即成功。勾选「启用本地 AI」。

## 三、配置项（存在软件设置里）

| 设置键 | 含义 | 默认 |
|---|---|---|
| `local_ai_enabled` | 是否启用本地 AI | 关 |
| `local_ai_base_url` | Ollama 地址 | `http://localhost:11434` |
| `local_ai_model` | 模型名 | `phi4` |

## 四、三类文件怎么处理

| 文件类型 | 处理方式 | 是否需要模型 |
|---|---|---|
| 结构化（.xlsx/.csv） | 直接读，秒级 | 否 |
| 数字文档（.pdf/.docx，有文字层） | 抽文字层 + 模型结构化 | 抽文字否；结构化是 |
| 图片 / 扫描件 / 小票（.png/.jpg…） | 模型 OCR + 理解 | 是 |

## 五、常见问题

- **没装 / 没启动 Ollama**：软件会提示安装步骤，不会崩，其它功能照常用。
- **慢**：纯 CPU / 4G 显存下，每份文件数十秒~2-3 分钟正常；建议后台批量跑。
- **识别错**：低置信项会标「待人工复核」（紫/黄底），你确认即可；金额一律以代码核对为准。
- **想用更快的云端 AI**：软件保留了联网 AI 入口（默认关），可在 AI 设置里另配；本地为默认。

## 六、技术对照（给维护者）

- 服务层：`costflow/services/local_ai.py`（健康检查 / provider / 配置 / model_caller）、
  `costflow/services/doc_intelligence/`（三类分流 + 固定 schema + 代码做算术校验）、
  `costflow/services/ai_chat.py`（结构化数据问答）。
- 复用 `costflow/services/ai.py` 的 `OpenAICompatibleProvider` 指向 Ollama 的 `/v1` 端点。
- 全部 mock 可单测：`tests/test_local_ai.py`、`tests/test_doc_intelligence.py`、`tests/test_ai_chat.py`。
