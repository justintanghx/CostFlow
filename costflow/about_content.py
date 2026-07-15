"""「软件信息」窗口的中英文内容(单一来源)。

owner 2026-06-16 定稿: 软件名 CostFlow_X / 创建人 汤怀鑫 / 当前版本随 schema 走(V{SCHEMA_VERSION}) /
不显示发布时间。中英两版结构一致, 由 ``about_html(is_english, version_label)`` 渲染成 HTML
供 QTextBrowser 展示; 语言跟随界面 EN/中 切换(对话框按打开时的语言取词)。

文字为产品文档体(克制、书面), 内容均据真实代码盘点而来; 版本演进 V1–V26 对应真实数据库升级。
"""

from __future__ import annotations

APP_NAME = "CostFlow_X"
CREATOR = "汤怀鑫"
COMPANY = "汤怀鑫·Cost工作室"  # owner 2026-06-25: 公司/工作室署名
COPYRIGHT = "Copyright © 2026 汤怀鑫·Cost工作室. 保留所有权利。"

# ---- 中文版 ----
ZH: dict[str, object] = {
    "creator_label": "创建人",
    "version_label": "当前版本",
    "tagline": "全过程成本数据整理分析，全视角动态成本展示",
    "problem_heading": "一、解决的问题",
    "problem": [
        "成本数据分散在多个系统与表格中，来源不同、格式各异、口径不一，长期依赖人工反复核对，"
        "既易出错，也难以支撑目标成本控制与动态成本跟踪。",
        "CostFlow_X 将各渠道数据自动汇入、对齐并归类，自动完成数万条成本记录的整理与分析。"
        "数据进入系统后，可随时从项目、成本科目、供应商、合同等多个维度查看与追踪，超支与偏差清晰可见。"
        "系统在数万条记录的规模下保持即时响应，支持多用户协同与离线使用，并内置翻译与 AI 分析能力。",
    ],
    "features_heading": "二、核心能力",
    "features": [
        (
            "数据归集与识别",
            "将多个线上系统导出的流水自动汇入，并将项目、供应商、成本科目归一至标准库。"
            "识别采用多级匹配策略，无法确定的条目会明确标识，已确认的结果保持稳定。",
        ),
        (
            "拆分与层级汇总",
            "单笔涉及多个项目或科目的支出，可按工天或比例自动拆分为明细，并支持人工调整。"
            "成本科目按层级逐级汇总，多种成本口径相互独立、互不重叠，从根本上避免重复计算。",
        ),
        (
            "多维度分析视角",
            "成本汇总、成本科目、合同台账、付款时间线、指标分析、供应商、项目信息、预算工作簿、"
            "成本报告等十余个视角，基于同一份数据即时重组呈现，满足不同岗位的查看需求。",
        ),
        (
            "接近 Excel 的操作体验",
            "支持行列冻结、分组折叠与小计、按类别合并的表头、多条件排序与筛选、全表检索，"
            "以及完整的撤销与重做。视图切换经预计算优化，几乎无需等待。",
        ),
        (
            "预算与报告",
            "导入的预算文件完整保留原有格式与公式，按内容自动去重并保存多个版本，历史版本可随时回溯。"
            "成本可在任一时点留存快照，用于不同阶段的预算执行对比与成本后评估。",
        ),
        (
            "本地文档智能",
            "内置离线文档识别，可读取票据并与系统数据自动核对，辅助成本科目归类与异常排查。"
            "所有运算与核对均由程序完成，模型仅用于识别与语言理解，财务数据始终可追溯。"
            "识别全程在本机运行，数据不出网。",
        ),
        (
            "协作、权限与审计",
            "支持账户登录与离线优先的数据同步，多人改动自动合并并保留冲突提示。"
            "权限按角色与项目范围划分；每一处数据变更完整留痕，形成可读的修改记录，"
            "并将数据操作与管理操作分开管理。",
        ),
    ],
    "history_heading": "三、版本演进（V0 → V31）",
    "history_cols": ("版本", "主要内容"),
    "history": [
        ("V0", "建立本地数据库、数据录入与撤销／重做机制"),
        ("V1", "项目识别、三级拆分，以及合同与预算的基础结构"),
        ("V2", "支持多个数据来源并行管理，缓存按来源隔离"),
        ("V3", "合同金额支持先规划、后执行，二者独立记录"),
        ("V4", "预算细化至行级（序号与说明）"),
        ("V5", "各数据来源独立记录刷新时间，增量更新互不覆盖"),
        ("V6", "每次修改记录原值、新值与操作人，全程可追溯"),
        ("V7", "一份合同可拆分至多个成本科目"),
        ("V8", "接入线上系统的已发生、待发生与动态成本，用于对账"),
        ("V9", "合同拆分支持审计备注"),
        ("V10", "合同区分规划与执行编号，支持招标与执行阶段对照"),
        ("V11", "统一汇入多个线上系统的交易流水，覆盖全维度字段"),
        ("V12", "建立云端数据镜像与智能识别字段，支撑多人协作与权限隔离"),
        ("V13", "工人名单支持版本化管理"),
        ("V14", "为关键数据表建立索引，提升大数据量查询响应"),
        ("V15", "按行级判断缓存有效性，仅重算发生变化的数据"),
        ("V16", "补齐历史数据的稳定映射"),
        ("V17", "成本科目释义支持软件内编辑；项目预算支持多版本管理"),
        ("V18", "支持人工指定支出归属合同，覆盖自动判定"),
        ("V19", "合同、项目、科目三层分解；引入中英文同义检索"),
        ("V20", "完善项目面积、类型与楼层等属性；新增合同投标状态"),
        ("V21", "支持时点成本汇总，用于时序对比与后评估"),
        ("V22", "区分汇总行下明细是否计入科目预算"),
        ("V23", "按项目归档的修改记录，以及误删数据的恢复"),
        ("V24", "引入账户登录、在线会话与角色化细粒度权限"),
        ("V25", "离线文档识别、成本科目语义匹配与本地核对，数据不出网"),
        ("V26", "修改记录跨设备汇总，采用追加式同步，云端保留近三个月"),
        ("V27", "录入未走线上流程但确已发生的费用，合成虚拟流程计入动态成本"),
        ("V28", "用户手改的拆分行支持跨设备同步（软删墓碑、跨机唯一键）"),
        ("V29", "「待发生 / 预算超支 / 预算结余」全软件统一口径：父级=Σ叶子（类 Excel 求和），新增「预算结余」列，待发生支持类 Excel 公式覆盖（父级手改自动清空后代叶子）"),
        ("V30", "AI 造价分析结果持久化并多机同步：一台机器分析的拆分建议，其他机器也能打开查看"),
        ("V31", "同步增量化：为云端镜像表引入内容指纹，仅同步真正变化的数据，避免无谓的重复上传与卡顿；并补强按项目数据恢复与同步失败可视化"),
    ],
}

# ---- 英文版 ----
EN: dict[str, object] = {
    "creator_label": "Creator",
    "version_label": "Version",
    "tagline": "Full-lifecycle cost organization and analysis — dynamic cost, viewed from every perspective.",
    "problem_heading": "The Problem",
    "problem": [
        "Cost data is scattered across many systems and spreadsheets — different sources, different "
        "formats, different conventions. Reconciling it by hand is slow and error-prone, and it makes "
        "target-cost control and dynamic cost tracking difficult.",
        "CostFlow_X automatically ingests, aligns, and classifies data from every channel, organizing "
        "and analyzing tens of thousands of cost records on its own. Once data is in the system, it can "
        "be viewed and tracked across projects, cost codes, suppliers, and contracts, making overruns "
        "and variances immediately clear. The system stays responsive at the scale of tens of thousands "
        "of records, supports multi-user collaboration and offline use, and includes built-in "
        "translation and AI analysis.",
    ],
    "features_heading": "Core Capabilities",
    "features": [
        (
            "Data ingestion and recognition",
            "Automatically ingests exported flows from multiple online systems and normalizes projects, "
            "suppliers, and cost codes to a standard library. Recognition uses a multi-stage matching "
            "strategy; uncertain entries are clearly flagged, and confirmed results stay stable.",
        ),
        (
            "Splitting and hierarchical roll-up",
            "A single expense spanning multiple projects or cost codes is split into line items "
            "automatically — by labor-days or by proportion — with manual adjustment supported. Cost "
            "codes roll up level by level, and the various cost measures are kept independent and "
            "non-overlapping, eliminating double-counting at the source.",
        ),
        (
            "Multi-dimensional views",
            "More than a dozen views — Cost Summary, Dynamic Cost, Contract Ledger, Payment Timeline, "
            "Metrics, Suppliers, Project Info, Budget Workbook, Cost Report, and more — reorganize the "
            "same data instantly to suit different roles.",
        ),
        (
            "A spreadsheet-grade experience",
            "Freeze rows and columns, collapse groups with subtotals, category-merged headers, "
            "multi-condition sorting and filtering, full-table search, and complete undo/redo. View "
            "switching is precomputed, so there is virtually no wait.",
        ),
        (
            "Budgets and reports",
            "Imported budget files retain their original formatting and formulas, are de-duplicated by "
            "content, and kept as multiple versions with full history. Cost can be captured as a "
            "snapshot at any point in time for budget-execution comparison and post-completion review.",
        ),
        (
            "On-device document intelligence",
            "Built-in offline document recognition reads receipts and reconciles them against system "
            "data, assisting cost-code classification and anomaly detection. All computation and "
            "reconciliation are performed in code — models are used only for recognition and language "
            "understanding — so financial figures remain fully auditable. Recognition runs entirely on "
            "the local machine; data never leaves it.",
        ),
        (
            "Collaboration, permissions, and audit",
            "Account-based login with offline-first synchronization; concurrent edits are merged "
            "automatically with conflict notifications. Permissions are scoped by role and by project. "
            "Every data change is fully recorded into a human-readable change log, with data operations "
            "and administrative operations kept separate.",
        ),
    ],
    "history_heading": "Version History (V0 → V31)",
    "history_cols": ("Version", "Highlights"),
    "history": [
        ("V0", "Established the local database, data entry, and undo/redo."),
        (
            "V1",
            "Project recognition, three-level splitting, and the initial structure for contracts and budgets.",
        ),
        ("V2", "Parallel management of multiple data sources, with caches isolated per source."),
        ("V3", "Contract amounts can be planned first and executed later, recorded independently."),
        ("V4", "Budgets detailed to the line level (item number and description)."),
        (
            "V5",
            "Each data source records its own refresh time; incremental updates no longer overwrite one another.",
        ),
        (
            "V6",
            "Every change records the original value, new value, and operator — fully traceable.",
        ),
        ("V7", "A single contract can be split across multiple cost codes."),
        (
            "V8",
            "Integrated incurred, committed, and dynamic cost from online systems for reconciliation.",
        ),
        ("V9", "Audit remarks for contract splits."),
        (
            "V10",
            "Contracts distinguish planned and execution numbering, supporting tender-vs-execution comparison.",
        ),
        (
            "V11",
            "Unified ingestion of transaction flows from multiple online systems, covering all dimensions.",
        ),
        (
            "V12",
            "Established the cloud data mirror and recognition fields, supporting collaboration and permission isolation.",
        ),
        ("V13", "Version management for the worker roster."),
        ("V14", "Indexed key tables to improve query response at scale."),
        ("V15", "Row-level cache validation — only changed data is recomputed."),
        ("V16", "Restored stable mappings for historical data."),
        (
            "V17",
            "In-app editing of cost-code definitions; multi-version management for project budgets.",
        ),
        ("V18", "Manual assignment of an expense to a contract, overriding automatic matching."),
        (
            "V19",
            "Three-tier breakdown across contract, project, and cost code; bilingual synonym search.",
        ),
        ("V20", "Completed project area, type, and floor attributes; added contract bid status."),
        (
            "V21",
            "Point-in-time cost snapshots for time-series comparison and post-completion review.",
        ),
        (
            "V22",
            "Distinguishes whether detail rows under a summary row count toward the cost-code budget.",
        ),
        ("V23", "Per-project change history and recovery of deleted data."),
        ("V24", "Account login, online sessions, and role-based fine-grained permissions."),
        (
            "V25",
            "Offline document recognition, semantic cost-code matching, and on-device reconciliation — data stays local.",
        ),
        (
            "V26",
            "Cross-device aggregation of change history via append-only sync, with about three months of cloud retention.",
        ),
        (
            "V27",
            "Capture expenses incurred outside the online workflow as synthetic flows counted in dynamic cost.",
        ),
        (
            "V28",
            "Cross-device sync of user-edited split rows (soft-delete tombstones, cross-machine unique keys).",
        ),
        (
            "V29",
            "Unified pending/overrun/surplus across every view: parent = sum of leaves (Excel-style); "
            "new \"Budget Surplus\" column; pending cost supports Excel-style override (parent edit "
            "auto-clears descendant leaves).",
        ),
        (
            "V30",
            "Persist AI cost-analysis results with cross-device sync — analyze on one machine, view on another.",
        ),
        (
            "V31",
            "Incremental sync: content fingerprints on cloud mirror tables so only genuinely changed "
            "data is synced, avoiding redundant uploads and lag; plus per-project data recovery and "
            "sync-failure visibility.",
        ),
    ],
}


def _esc(text: str) -> str:
    """最小 HTML 转义(内容里基本只有 & 需要处理)。"""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def about_html(is_english: bool = False, version_label: str = "V26") -> str:
    """渲染「软件信息」HTML(供 QTextBrowser)。``version_label`` 由调用方按 schema 版本传入。"""
    data = EN if is_english else ZH
    creator_label = _esc(data["creator_label"])  # type: ignore[index]
    version_lbl = _esc(data["version_label"])  # type: ignore[index]
    tagline = _esc(data["tagline"])  # type: ignore[index]

    parts: list[str] = []
    parts.append(
        f"<h2 style='margin-bottom:2px'>{_esc(APP_NAME)}</h2>"
        f"<p style='color:#5f6368;margin-top:0'>"
        f"{creator_label}&nbsp;&nbsp;{_esc(CREATOR)}"
        f"&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;{version_lbl}&nbsp;&nbsp;{_esc(version_label)}</p>"
        f"<p style='color:#1a73e8;font-style:italic'>{tagline}</p>"
        f"<hr>"
    )

    parts.append(f"<h3>{_esc(data['problem_heading'])}</h3>")  # type: ignore[index]
    for para in data["problem"]:  # type: ignore[index]
        parts.append(f"<p>{_esc(para)}</p>")

    parts.append(f"<h3>{_esc(data['features_heading'])}</h3>")  # type: ignore[index]
    features: list[tuple[str, str]] = data["features"]  # type: ignore[assignment]
    for title, body in features:
        parts.append(f"<p><b>{_esc(title)}</b><br>{_esc(body)}</p>")

    parts.append(f"<h3>{_esc(data['history_heading'])}</h3>")  # type: ignore[index]
    col_ver, col_text = data["history_cols"]  # type: ignore[misc]
    rows = [
        "<table cellspacing='0' cellpadding='4' style='border-collapse:collapse'>",
        f"<tr style='background:#f1f3f4'>"
        f"<th align='left'>{_esc(col_ver)}</th><th align='left'>{_esc(col_text)}</th></tr>",
    ]
    history: list[tuple[str, str]] = data["history"]  # type: ignore[assignment]
    for ver, text in history:
        rows.append(f"<tr><td valign='top'><b>{_esc(ver)}</b></td><td>{_esc(text)}</td></tr>")
    rows.append("</table>")
    parts.append("".join(rows))

    # ★署名页脚(owner 2026-06-25): 公司/工作室 + 版权
    parts.append(
        f"<hr><p style='color:#9aa0a6;font-size:11px;margin-top:6px'>"
        f"{_esc(COMPANY)}<br>{_esc(COPYRIGHT)}</p>"
    )

    return "<div>" + "".join(parts) + "</div>"
