# 本地 AI 安装与使用指南（CostFlow 大改造 III · F 批）

> 纯本地、全离线运行。所有文档与数据**不出本机**，不联网、不上传。首次运行较慢属正常（owner 决策：纯本地慢点没关系）。

## 一、它能做什么

- **识别文档**：把发票 / 小票 / 合同 / 扫描件里的金额、供应商、日期等抽成结构化数据（图片/扫描件用本机 **RapidOCR** 读字，纯 CPU 几秒钟）。
- **本地核对所选行**（流程/科目视角右键「本地核对所选行（OCR对账）…」）：读这一行的附件 → OCR → 把**文件里的值**和**系统识别值**逐项比对（项目 / 收款单位 / Cost Code / 金额 / 拆分），并用**嵌入模型**把发票明细语义对到 Cost Code 提议拆分 → 弹窗「左=系统识别值 / 中=AI分析值 / 右=勾选」，勾选即写回本行（紫色、可撤销）。
- **识别复核**：对软件没识别准的 Cost Code / 收款单位做二次复核。
- **软件内对话框**：对已经整理好的成本数据问答（例如「560 项目动态成本超预算的科目有哪些？」）。

**铁律：算术由软件代码做，AI 只负责"看懂文字、组织语言"。** 每张发票的小计/合计都由代码重新核对，对不上会标「待人工复核」，不会盲信模型的数字。

## 二、安装步骤

### A. 看图识字 + 自动拆 Cost Code（**必备，纯本机、无需 Ollama**）

随软件依赖一次性安装即可（命令提示符 / PowerShell 在项目目录运行）：

```
pip install -r requirements.txt
```

这会装上：

- **RapidOCR**（`rapidocr-onnxruntime`）：把图片 / 扫描件 / 小票上的字读出来——纯 CPU，几秒一张，**不需要 Ollama / 不需要显卡**。
- **fastembed 嵌入模型**（约 130MB）：把发票明细语义对到 Cost Code。首次「本地核对」时自动下载到 `~/.costflow/models/fastembed`（持久缓存，仅一次）。
- **pymupdf**：把无文字层的扫描 PDF 渲成图再交 RapidOCR。

装好后，**图片/扫描件识别、本地核对、自动拆 Cost Code 立即可用**，无需任何额外设置。

### B. 「组织语言 / 对话框」用的小模型（**可选**，要 Ollama）

只有「软件内对话框」和把结果转成更顺的人话才需要本地大模型；**看图识字、对账、拆 Cost Code 都不需要它**。

1. 装 Ollama：打开 <https://ollama.com> 下载 Windows 版安装并启动（后台运行，默认 `http://localhost:11434`）。
2. 拉一个**文本**小模型（本机 GTX1050 4G 显存，建议小的）：

   ```
   ollama pull phi4-mini
   ```

   > 注意：`ollama pull phi4` 是 14B 纯文本大模型，**本机跑不动、且不会看图**；看图一律走上面的 RapidOCR。

3. 回到 CostFlow「AI ▾ → 本地 AI 设置」→ 填地址 + 模型名（如 `phi4-mini`）→「检测」→ 勾「启用本地 AI」。

## 三、配置项（存在软件设置里）

| 设置键 | 含义 | 默认 |
|---|---|---|
| `local_ai_enabled` | 是否启用本地 AI（仅影响"组织语言/对话"，不影响 OCR/对账） | 关 |
| `local_ai_base_url` | Ollama 地址 | `http://localhost:11434` |
| `local_ai_model` | 模型名（仅对话框/组织语言用） | `phi4-mini` |

## 四、文件怎么处理

| 文件类型 | 处理方式 | 需要 Ollama 吗 |
|---|---|---|
| 结构化（.xlsx/.csv） | 直接读，秒级 | 否 |
| 数字文档（.pdf/.docx，有文字层） | 抽文字层 → 规则抽取（有模型则更准） | 否（可选） |
| 图片 / 扫描件 / 小票（.png/.jpg…） | **RapidOCR 读字** → 规则/嵌入抽结构 | 否（看图不靠 Ollama） |
| 无文字层扫描 PDF | pymupdf 栅格化 → RapidOCR | 否 |

## 五、常见问题

- **没装 / 没启动 Ollama**：不影响看图识字、本地核对、拆 Cost Code（这些纯 RapidOCR + 嵌入）；只是「对话框」不可用，软件会提示，不会崩。
- **慢**：纯 CPU 下，每张图 OCR 几秒~十几秒正常；首次「本地核对」会先下嵌入模型（约 130MB，仅一次）。
- **识别错**：低置信项会标「待人工复核」（紫/黄底），你确认即可；金额一律以代码核对为准。
- **嵌入模型下载失败**：把环境变量 `HF_HUB_DISABLE_XET=1` 设上再重试（绕开个别网络下的 xet 卡顿）。
- **想用更快的云端 AI**：软件保留了联网 AI 入口（默认关），可在 AI 设置里另配；本地为默认。

## 六、技术对照（给维护者）

- 服务层 `costflow/services/doc_intelligence/`：
  - `ocr.py`（RapidOCR 引擎 + pymupdf 栅格化，"眼睛"）；
  - `extract.py`（三类分流 + 规则抽取 `parse_text_document`；图片走 OCR→文字→模型/规则，模型不再看图）；
  - `schema.py`（固定 schema + **代码做算术**校验 + `ReconItem`）；
  - `reconcile.py`（系统识别值 vs 文件抽取值 逐项对账，纯代码）；
  - `semantic_map.py`（fastembed 嵌入：明细→Cost Code 语义映射 + 按码提议拆分；`recognition_bridge.py` 字面层）；
  - `review.py`（组装 6 段复核包 `RecordReview`）。
- `costflow/services/local_ai.py`（Ollama 健康检查 / provider / 配置 / model_caller）、`costflow/services/ai_chat.py`（结构化数据问答）。
- UI：`costflow/views/doc_review_dialog.py`（左系统/中AI/右勾选 审阅弹窗）、`costflow/workers/doc_reconcile_worker.py`（后台 OCR+对账）；写回复用控制器 `_v2_apply_ai_suggestions`（白名单 + 紫色 + 撤销）。
- 复用 `costflow/services/ai.py` 的 `OpenAICompatibleProvider` 指向 Ollama 的 `/v1` 端点。
- 全部 mock 可单测：`tests/test_doc_intelligence.py`、`test_doc_intel_ocr.py`、`test_doc_intel_reconcile.py`、`test_doc_intel_semantic.py`、`test_doc_intel_review.py`、`test_doc_review_dialog.py`、`test_doc_intel_store.py`、`test_local_ai.py`、`test_ai_chat.py`。
