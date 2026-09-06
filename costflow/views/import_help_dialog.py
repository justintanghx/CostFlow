"""User-facing format contract for the eleven formal cloud imports.

The dialog describes the current server-side file-import surface.  It is
deliberately read-only: opening it never reads a file, starts a preview, or
writes business data.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
)

from costflow.services.i18n import current_language, t

IMPORT_HELP_TYPES = (
    "source_speed_lark",
    "source_payment_lark",
    "source_ramp",
    "project_master",
    "vendor_master",
    "off_process_cost",
    "project_area",
    "project_budget",
    "contract_ledger",
    "worker_roster",
    "cost_code_dict",
)


@dataclass(frozen=True)
class ImportHelpSpec:
    import_type: str
    title_zh: str
    title_en: str
    body_zh: str
    body_en: str

    def title(self, language: str) -> str:
        return self.title_en if language == "en" else self.title_zh

    def body(self, language: str) -> str:
        return self.body_en if language == "en" else self.body_zh


_COMMON_ZH = """
<hr>
<p><b>所有正式云端导入的共同流程</b></p>
<ol>
  <li>选择文件后先生成只读<b>预览</b>；检查行数、无法识别列、重复项、警告和影响范围。</li>
  <li>只有用户明确<b>确认</b>后才写入 PostgreSQL；取消预览不会改变业务数据。</li>
  <li>导入失败必须显示原因，不会无提示地跳过整个操作。</li>
</ol>
"""

_COMMON_EN = """
<hr>
<p><b>Workflow shared by every formal cloud import</b></p>
<ol>
  <li>Selecting a file creates a read-only <b>preview</b> first. Review row counts,
      unmatched columns, duplicates, warnings, and scope.</li>
  <li>PostgreSQL changes occur only after explicit <b>confirm</b>. Cancelling the
      preview leaves business data unchanged.</li>
  <li>A failed import must show its reason; the action must not silently do nothing.</li>
</ol>
"""


def _spec(
    import_type: str,
    title_zh: str,
    title_en: str,
    body_zh: str,
    body_en: str,
) -> ImportHelpSpec:
    return ImportHelpSpec(
        import_type,
        title_zh,
        title_en,
        body_zh + _COMMON_ZH,
        body_en + _COMMON_EN,
    )


IMPORT_HELP_SPECS = (
    _spec(
        "source_speed_lark",
        "Speed Lark 流程",
        "Speed Lark source",
        """
<p><b>导入类型：</b><code>source_speed_lark</code></p>
<p><b>文件：</b>Speed 原始 Excel 导出。至少保留以下任一原始工作表名：</p>
<ul>
  <li><code>Construction Cost Request</code></li>
  <li><code>Construction Cost Request（1）</code></li>
  <li><code>Construction Cost Request（1）（2）</code></li>
</ul>
<p><b>必填结构：</b>第 A 列必须是非空流程编号（原始导出标题通常为
<code>Request No.</code>），第 B 列为状态。Speed 的成熟转换器还会读取固定位置列和
<code>Payment Company</code>、Cost Code 等原始标题，所以这里<b>不提供可重排列的别名合同</b>：
请直接上传原始导出，不要改列顺序、改标题或删列。</p>
<p>每个非空 Request No. 是流程审计证据；状态、金额、附件和流程描述均以原始导出为准。</p>
""",
        """
<p><b>Import type:</b> <code>source_speed_lark</code></p>
<p><b>File:</b> the original Speed Excel export. Keep at least one original sheet:</p>
<ul>
  <li><code>Construction Cost Request</code></li>
  <li><code>Construction Cost Request（1）</code></li>
  <li><code>Construction Cost Request（1）（2）</code></li>
</ul>
<p><b>Required structure:</b> column A must contain a non-empty workflow identifier
(normally exported as <code>Request No.</code>) and column B is status. The mature
Speed transformer also reads fixed-position columns and original headers such as
<code>Payment Company</code> and Cost Code. It therefore has <b>no alias contract
that permits column reordering</b>: upload the original export without renaming,
reordering, or deleting columns.</p>
<p>Each non-empty Request No. remains workflow audit evidence. Status, amount,
attachments, and workflow descriptions come from the original export.</p>
""",
    ),
    _spec(
        "source_payment_lark",
        "Payment Lark 流程",
        "Payment Lark source",
        """
<p><b>导入类型：</b><code>source_payment_lark</code></p>
<p><b>文件：</b>Payment 原始 Excel 导出；工作表名必须为
<code>Payment Request 2026</code>。</p>
<p><b>必填结构：</b>第 A 列是非空流程编号（原始标题通常为
<code>Request No.</code>），第 B 列为状态。成熟转换器同时读取固定位置列和原始导出标题，
所以这里不提供可重排列的表头别名；请保留原始流程列。</p>
<p><code>Level</code> 为可选但建议保留；它把付款流程细分为 Entity Expense、
Project Expense、Hard Cost 与 Soft Cost。附件列可使用原始导出的
Invoice/Receipt/Attachment 类标题。</p>
""",
        """
<p><b>Import type:</b> <code>source_payment_lark</code></p>
<p><b>File:</b> the original Payment Excel export with the exact sheet name
<code>Payment Request 2026</code>.</p>
<p><b>Required structure:</b> column A is the non-empty workflow identifier
(normally <code>Request No.</code>) and column B is status. The mature transformer
also reads fixed-position columns and original exported headers, so there is no
header-alias contract that permits reordering; keep the original workflow columns.</p>
<p><code>Level</code> is optional but recommended. It distinguishes Entity Expense,
Project Expense, Hard Cost, and Soft Cost. Original Invoice/Receipt/Attachment
headers are accepted for attachment evidence.</p>
""",
    ),
    _spec(
        "source_ramp",
        "Ramp（两个完整表单）",
        "Ramp (two complete forms)",
        """
<p><b>导入类型：</b><code>source_ramp</code>；支持 CSV、XLSX/XLSM，或包含这些表的 ZIP。</p>
<p>导入时必须先选择正确表单：</p>
<ul>
  <li><code>other_ramp</code>：必须使用 <code>Cost Code ID</code> +
      <code>Cost Code</code>。</li>
  <li><code>construction_ramp</code>：必须使用
      <code>Sage Intacct Cost Code ID</code> +
      <code>Sage Intacct Cost Code</code>。</li>
</ul>
<p><b>两个表单共同必填表头：</b><code>Transaction Date</code>、
<code>Intacct Project</code>、<code>Has Receipt</code>、<code>Receipts Link</code>、
<code>Memo</code>、<code>Intacct Category</code>、对应表单的两列 Cost Code、
<code>User</code>、<code>Card Last 4</code>、<code>Merchant Name</code>、
<code>Amount</code>。这些表头按名称识别，不按列位置识别。</p>
<p><b>Link 规则：</b><code>Receipts Link</code> 每行必填。
<code>Transaction Link</code> 可选；若填写，必须与 Receipts Link 的完整值完全一致。
同一个 Link 可以合法对应多笔不同 Ramp 费用，不能把 Link 当作单行唯一身份。</p>
<p><b>完整上传：</b>用户每次上传该 form 的 <b>complete form（完整表单）</b>，不是只传新增行。
云端预览会识别既有、新增、变化和该 form 范围内的退休行。</p>
<p><b>重复 multiset：</b>内容相同的多行仍按出现次数分别保留；重传同一完整表单只可增加审计收据，
不得重复 source row、投影、业务 revision 或 compute job。</p>
<p><b>人工修改保护：</b>重导不得静默覆盖人工拆分、识别、项目/成本码/合同归属或其他已证明的人工修改。
无法可靠一一匹配时，预览必须 fail-closed 并要求人工处理。</p>
""",
        """
<p><b>Import type:</b> <code>source_ramp</code>. CSV, XLSX/XLSM, and ZIP archives
containing those tables are supported.</p>
<p>Select the correct form before upload:</p>
<ul>
  <li><code>other_ramp</code> requires <code>Cost Code ID</code> plus
      <code>Cost Code</code>.</li>
  <li><code>construction_ramp</code> requires
      <code>Sage Intacct Cost Code ID</code> plus
      <code>Sage Intacct Cost Code</code>.</li>
</ul>
<p><b>Headers required by both forms:</b> <code>Transaction Date</code>,
<code>Intacct Project</code>, <code>Has Receipt</code>, <code>Receipts Link</code>,
<code>Memo</code>, <code>Intacct Category</code>, the form-specific Cost Code pair,
<code>User</code>, <code>Card Last 4</code>, <code>Merchant Name</code>, and
<code>Amount</code>. Headers are matched by name, never by column position.</p>
<p><b>Link rule:</b> <code>Receipts Link</code> is required on every row.
<code>Transaction Link</code> is optional; when present, its complete value must
exactly equal Receipts Link. The same Link may legitimately represent several
different Ramp charges, so Link alone is never a row identity.</p>
<p><b>Complete upload:</b> each upload is the selected form's <b>complete form</b>,
not an added-rows-only file. The cloud preview identifies existing, new, changed,
and form-scoped retired rows.</p>
<p><b>Duplicate multiset:</b> identical rows remain separate occurrences. Re-uploading
the same complete form may add an audit receipt, but must not duplicate source rows,
projections, business revisions, or compute jobs.</p>
<p><b>Protection for manual edits:</b> a re-import must not silently overwrite manual
splits, recognition, project/cost-code/contract attribution, or other proven manual
edits. A match that is not reliably one-to-one fails closed in preview.</p>
""",
    ),
    _spec(
        "project_master",
        "项目主数据",
        "Project master",
        """
<p><b>导入类型：</b><code>project_master</code></p>
<p><b>最低有效字段：</b>Project Name 必须非空。建议同时提供：</p>
<ul>
  <li>Project ID：<code>Project ID</code> / <code>project_id</code> /
      <code>项目ID</code>（仅用于保持已有记录的内部稳定关联）</li>
  <li>Project Number：<code>Project Number</code> / <code>project_number</code> /
      <code>项目编号</code> / <code>编号</code></li>
  <li>Project Name：<code>Project Name</code> / <code>Project</code> /
      <code>项目名称</code> / <code>项目</code></li>
</ul>
<p>系统只按项目名称识别和勾稽项目。项目编号只用于显示，不参与识别、匹配或勾稽。</p>
""",
        """
<p><b>Import type:</b> <code>project_master</code></p>
<p><b>Minimum usable data:</b> Project Name must be non-empty. Providing all of
the following is recommended:</p>
<ul>
  <li>Project ID: <code>Project ID</code> / <code>project_id</code> /
      <code>项目ID</code> (only preserves the stable internal relation of an
      existing record)</li>
  <li>Project Number: <code>Project Number</code> / <code>project_number</code> /
      <code>项目编号</code> / <code>编号</code></li>
  <li>Project Name: <code>Project Name</code> / <code>Project</code> /
      <code>项目名称</code> / <code>项目</code></li>
</ul>
<p>CostFlow identifies and links projects only by project name. Project numbers
are display-only and never participate in recognition, matching, or linking.</p>
""",
    ),
    _spec(
        "vendor_master",
        "供应商主数据（含 Vendor Scope）",
        "Vendor master (includes Vendor Scope)",
        """
<p><b>导入类型：</b><code>vendor_master</code></p>
<p><b>最低有效字段：</b>供应商名称必须非空。桌面导入支持选择工作表、前50行内的表头行及对应列；Excel格式为xlsx/xlsm。识别别名：</p>
<ul>
  <li>Vendor ID：<code>Vendor ID</code> / <code>vendor_id</code> /
      <code>供应商编号</code> / <code>供应商ID</code></li>
  <li>Vendor Number：<code>Vendor Number</code> / <code>vendor_number</code> /
      <code>供应商编号</code> / <code>编号</code></li>
  <li>Vendor Name：<code>Vendor Name</code> / <code>Supplier</code> /
      <code>Supplier Name</code> / <code>供应商名称</code> / <code>供应商</code></li>
  <li>Vendor Scope：<code>Scope of Work</code> / <code>承包范围</code> /
      <code>供应范围</code></li>
</ul>
<p>承包范围和承包范围对应科目代码随供应商名单导入。代码可选列；多个代码用分号分隔，必须在科目字典中存在。不导入代码时保留已有人工代码；自动代码根据承包范围更新。</p>
""",
        """
<p><b>Import type:</b> <code>vendor_master</code></p>
<p><b>Minimum usable data:</b> Supplier Name must be non-empty. The desktop lets you choose an xlsx/xlsm worksheet, a header in its first 50 rows, and source columns.
Recognized aliases:</p>
<ul>
  <li>Vendor ID: <code>Vendor ID</code> / <code>vendor_id</code> /
      <code>供应商编号</code> / <code>供应商ID</code></li>
  <li>Vendor Number: <code>Vendor Number</code> / <code>vendor_number</code> /
      <code>供应商编号</code> / <code>编号</code></li>
  <li>Vendor Name: <code>Vendor Name</code> / <code>Supplier</code> /
      <code>Supplier Name</code> / <code>供应商名称</code> / <code>供应商</code></li>
  <li>Vendor Scope: <code>Scope of Work</code> / <code>承包范围</code> /
      <code>供应范围</code></li>
</ul>
<p>Scope and optional Scope Cost Codes travel with the supplier import. Separate multiple codes with semicolons; every code must exist in the dictionary. Omitting codes preserves manual defaults; automatic defaults follow the scope.</p>
""",
    ),
    _spec(
        "off_process_cost",
        "无流程成本",
        "Off-process cost",
        """
<p><b>导入类型：</b><code>off_process_cost</code></p>
<p><b>最低有效字段：</b>Project ID 或 Project Name 至少一个非空；正式成本行还应提供 Amount。
常用表头别名：</p>
<ul>
  <li>Project：<code>Project ID</code> / <code>project_id</code> /
      <code>Project Name</code> / <code>Project</code> / <code>项目名称</code> / <code>项目</code></li>
  <li>Cost Code：<code>Cost Code</code> / <code>cost_code</code> /
      <code>科目</code> / <code>科目代码</code></li>
  <li>Amount：<code>Amount</code> / <code>金额</code> / <code>成本金额</code></li>
  <li>Item/Description：<code>Item</code> / <code>Cost Item</code> /
      <code>费用项</code>；<code>Description</code> / <code>Desc</code> /
      <code>说明</code> / <code>描述</code></li>
  <li>Vendor/Payee/Date：<code>Vendor ID</code>、<code>Payee</code> /
      <code>Vendor</code> / <code>Supplier</code>、<code>Date</code> / <code>Pay Date</code></li>
  <li>动态成本开关：<code>Include</code> / <code>Include in Dynamic</code> /
      <code>计入动态成本</code> / <code>是否计入</code></li>
</ul>
""",
        """
<p><b>Import type:</b> <code>off_process_cost</code></p>
<p><b>Minimum usable data:</b> either Project ID or Project Name must be non-empty;
a real cost row should also provide Amount. Common header aliases:</p>
<ul>
  <li>Project: <code>Project ID</code> / <code>project_id</code> /
      <code>Project Name</code> / <code>Project</code> / <code>项目名称</code> / <code>项目</code></li>
  <li>Cost Code: <code>Cost Code</code> / <code>cost_code</code> /
      <code>科目</code> / <code>科目代码</code></li>
  <li>Amount: <code>Amount</code> / <code>金额</code> / <code>成本金额</code></li>
  <li>Item/Description: <code>Item</code> / <code>Cost Item</code> /
      <code>费用项</code>; <code>Description</code> / <code>Desc</code> /
      <code>说明</code> / <code>描述</code></li>
  <li>Vendor/Payee/Date: <code>Vendor ID</code>, <code>Payee</code> /
      <code>Vendor</code> / <code>Supplier</code>, <code>Date</code> / <code>Pay Date</code></li>
  <li>Dynamic-cost switch: <code>Include</code> / <code>Include in Dynamic</code> /
      <code>计入动态成本</code> / <code>是否计入</code></li>
</ul>
""",
    ),
    _spec(
        "project_area",
        "项目面积/属性",
        "Project area / attributes",
        """
<p><b>导入类型：</b><code>project_area</code></p>
<p><b>三类必填表头：</b></p>
<ul>
  <li>属性名：<code>Name</code> / <code>属性</code> / <code>名称</code> / <code>Item</code></li>
  <li>值：<code>Notes</code> / <code>Value</code> / <code>面积</code> /
      <code>数值</code> / <code>值</code></li>
  <li>项目：<code>Project</code> / <code>项目</code> / <code>标准项目</code></li>
</ul>
<p>项目列按项目主数据匹配。支持 Construction Type、Zone、Occupancy Group、Lot Size、
各楼层、Garage、Porch、ADU 等竖排属性；同项目的可求和面积会按规则汇总。</p>
""",
        """
<p><b>Import type:</b> <code>project_area</code></p>
<p><b>Three required header groups:</b></p>
<ul>
  <li>Attribute name: <code>Name</code> / <code>属性</code> / <code>名称</code> / <code>Item</code></li>
  <li>Value: <code>Notes</code> / <code>Value</code> / <code>面积</code> /
      <code>数值</code> / <code>值</code></li>
  <li>Project: <code>Project</code> / <code>项目</code> / <code>标准项目</code></li>
</ul>
<p>The Project column resolves against project master data. Supported vertical
attributes include Construction Type, Zone, Occupancy Group, Lot Size, floors,
Garage, Porch, and ADU. Additive areas are summed per project.</p>
""",
    ),
    _spec(
        "project_budget",
        "项目预算",
        "Project budget",
        """
<p><b>导入类型：</b><code>project_budget</code></p>
<p><b>文件：</b>Excel；每个工作表代表一个项目，工作表名用作项目匹配提示。</p>
<p><b>必填识别列：</b>Cost Code。别名：
<code>Cost Code</code> / <code>Cost Codes</code> / <code>cost_code</code> /
<code>CostCode</code> / <code>科目代码</code> / <code>科目编码</code> /
<code>成本科目</code> / <code>Code</code> / <code>科目</code>。</p>
<p>建议同时提供预算金额；别名为 <code>Budget</code> / <code>Budget Amount</code> /
<code>预算</code> / <code>预算金额</code> / <code>Amount</code> /
<code>Total</code> / <code>合计</code>。还支持 Item、Description、Quantity、Unit、
Unit Price、Remark 及其常用中英文别名。</p>
<p>预览必须显示表头行、列映射和工作表→项目匹配；未匹配项目不得静默导入。</p>
""",
        """
<p><b>Import type:</b> <code>project_budget</code></p>
<p><b>File:</b> Excel. Each sheet represents one project; the sheet name is the
project matching hint.</p>
<p><b>Required recognized column:</b> Cost Code. Aliases:
<code>Cost Code</code> / <code>Cost Codes</code> / <code>cost_code</code> /
<code>CostCode</code> / <code>科目代码</code> / <code>科目编码</code> /
<code>成本科目</code> / <code>Code</code> / <code>科目</code>.</p>
<p>Budget amount is strongly recommended. Aliases include <code>Budget</code> /
<code>Budget Amount</code> / <code>预算</code> / <code>预算金额</code> /
<code>Amount</code> / <code>Total</code> / <code>合计</code>. Item, Description,
Quantity, Unit, Unit Price, and Remark also accept their common English and
Chinese aliases.</p>
<p>Preview must show the header row, column mapping, and sheet-to-project match.
An unmatched project must not be imported silently.</p>
""",
    ),
    _spec(
        "contract_ledger",
        "合同台账（含 Contract Scope）",
        "Contract ledger (includes Contract Scope)",
        """
<p><b>导入类型：</b><code>contract_ledger</code></p>
<p><b>关键表头：</b>Contract Scope 与 Vendor 至少应被识别；正式合同建议同时提供 Project 与 Amount。</p>
<ul>
  <li>Project：<code>Project Name</code> / <code>Project</code> /
      <code>项目名称</code> / <code>项目名</code> / <code>项目</code></li>
  <li>Contract Scope：<code>Scope of Work</code> / <code>Scope</code> /
      <code>合同范围</code> / <code>合同名称</code> / <code>承包范围</code> / <code>范围</code></li>
  <li>Vendor：<code>Vendor Name</code> / <code>Vendor</code> /
      <code>Supplier</code> / <code>Supplier Name</code> /
      <code>供应商名称</code> / <code>供应商</code> / <code>收款单位</code></li>
  <li>Amount 优先级：<code>Final Contract Price</code>，其次
      <code>Proposal Amount</code>，再其次 <code>Contract Amount</code> /
      <code>Amount</code> / <code>合同金额</code> / <code>金额</code></li>
</ul>
<p>还识别 Award Status，或成对的 Awarded + Awarded Bidder，以及日期、承包方式、预览/下载链接和备注。</p>
<p>Contract Scope 随 <code>contract_ledger</code> 导入；没有独立的 Contract Scope import type。</p>
""",
        """
<p><b>Import type:</b> <code>contract_ledger</code></p>
<p><b>Key headers:</b> Contract Scope and Vendor should be recognized. A usable
contract should also provide Project and Amount.</p>
<ul>
  <li>Project: <code>Project Name</code> / <code>Project</code> /
      <code>项目名称</code> / <code>项目名</code> / <code>项目</code></li>
  <li>Contract Scope: <code>Scope of Work</code> / <code>Scope</code> /
      <code>合同范围</code> / <code>合同名称</code> / <code>承包范围</code> / <code>范围</code></li>
  <li>Vendor: <code>Vendor Name</code> / <code>Vendor</code> /
      <code>Supplier</code> / <code>Supplier Name</code> /
      <code>供应商名称</code> / <code>供应商</code> / <code>收款单位</code></li>
  <li>Amount precedence: <code>Final Contract Price</code>, then
      <code>Proposal Amount</code>, then <code>Contract Amount</code> /
      <code>Amount</code> / <code>合同金额</code> / <code>金额</code></li>
</ul>
<p>Award Status, or the Awarded + Awarded Bidder pair, is also recognized, along
with date, contracting method, preview/download links, and remarks.</p>
<p>Contract Scope travels with <code>contract_ledger</code>; it is not a separate
import type.</p>
""",
    ),
    _spec(
        "worker_roster",
        "工人名单",
        "Worker roster",
        """
<p><b>导入类型：</b><code>worker_roster</code></p>
<p><b>结构化文件必填：</b>姓名列。别名：
<code>工人姓名</code> / <code>姓名</code> / <code>工人</code> /
<code>Name</code> / <code>Worker</code> / <code>Worker Name</code> /
<code>工人名称</code>。</p>
<p>可选列：</p>
<ul>
  <li>工种：Trade / Labor Trade / 工种 / 岗位 / 职责 / 职务 / 专业等；</li>
  <li>日薪：Day Rate / 日薪 / 日工资 / 日单价；</li>
  <li>时薪：Hour Rate / 时薪 / 时工资 / 小时工资 / 时单价；</li>
  <li>Cost Code：Cost Code / CostCode / 科目 / 科目代码 / 对应 Cost Code。</li>
</ul>
<p>兼容无表头的三列旧名单（姓名、工种、Cost Code），但预览必须能识别出 Cost Code 列；
新文件应使用明确表头。</p>
""",
        """
<p><b>Import type:</b> <code>worker_roster</code></p>
<p><b>Required for a structured file:</b> a name column. Aliases:
<code>工人姓名</code> / <code>姓名</code> / <code>工人</code> /
<code>Name</code> / <code>Worker</code> / <code>Worker Name</code> /
<code>工人名称</code>.</p>
<p>Optional columns:</p>
<ul>
  <li>Trade: Trade / Labor Trade / 工种 / 岗位 / 职责 / 职务 / 专业, and related aliases;</li>
  <li>Day rate: Day Rate / 日薪 / 日工资 / 日单价;</li>
  <li>Hour rate: Hour Rate / 时薪 / 时工资 / 小时工资 / 时单价;</li>
  <li>Cost Code: Cost Code / CostCode / 科目 / 科目代码 / 对应 Cost Code.</li>
</ul>
<p>The legacy headerless three-column roster (name, trade, Cost Code) remains
compatible only when preview can reliably identify the Cost Code column. New
files should use explicit headers.</p>
""",
    ),
    _spec(
        "cost_code_dict",
        "成本代码字典",
        "Cost-code dictionary",
        """
<p><b>导入类型：</b><code>cost_code_dict</code></p>
<p><b>必填表头：</b>Cost Code。别名：
<code>Cost Code</code> / <code>CostCode</code> / <code>代码</code> / <code>科目代码</code>。</p>
<p>可选说明列：</p>
<ul>
  <li>Description：<code>Description</code> / <code>名称</code> / <code>描述</code></li>
  <li>英文 Scope：<code>Explanation of Scope</code> / <code>Scope</code> /
      <code>Explanation</code></li>
  <li>中文 Scope：<code>科目释义</code> / <code>解释</code> /
      <code>中文释义</code> / <code>科目解释</code></li>
  <li>中文描述：<code>中文描述</code> / <code>中文名称</code> /
      <code>Description ZH</code></li>
</ul>
<p>解析器先尝试第 2 行作为表头（兼容合并标题行），失败后回退第 1 行。
只有以数字开头的非空 Cost Code 行进入预览。</p>
""",
        """
<p><b>Import type:</b> <code>cost_code_dict</code></p>
<p><b>Required header:</b> Cost Code. Aliases:
<code>Cost Code</code> / <code>CostCode</code> / <code>代码</code> / <code>科目代码</code>.</p>
<p>Optional description columns:</p>
<ul>
  <li>Description: <code>Description</code> / <code>名称</code> / <code>描述</code></li>
  <li>English Scope: <code>Explanation of Scope</code> / <code>Scope</code> /
      <code>Explanation</code></li>
  <li>Chinese Scope: <code>科目释义</code> / <code>解释</code> /
      <code>中文释义</code> / <code>科目解释</code></li>
  <li>Chinese description: <code>中文描述</code> / <code>中文名称</code> /
      <code>Description ZH</code></li>
</ul>
<p>The parser first tries row 2 as the header (for a merged title row), then
falls back to row 1. Only non-empty Cost Codes beginning with a digit enter preview.</p>
""",
    ),
)

if tuple(spec.import_type for spec in IMPORT_HELP_SPECS) != IMPORT_HELP_TYPES:
    raise RuntimeError("import help entries must match the eleven formal import types")


class ImportHelpDialog(QDialog):
    """Read-only, bilingual help for the formal cloud file-import contract."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._language = current_language()
        self.setObjectName("ImportHelpDialog")
        self.setWindowTitle(t("dlg.import_help.title", "云端导入格式说明"))
        self.resize(980, 680)
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)

        self.intro = QLabel(t("dlg.import_help.intro"), self)
        self.intro.setWordWrap(True)
        self.intro.setStyleSheet("color:#555;padding:4px;")
        outer.addWidget(self.intro)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        outer.addWidget(splitter, 1)

        self.list = QListWidget(splitter)
        self.list.setObjectName("ImportHelpTypeList")
        for spec in IMPORT_HELP_SPECS:
            item = QListWidgetItem(spec.title(self._language), self.list)
            item.setData(Qt.ItemDataRole.UserRole, spec.import_type)
        self.list.setMinimumWidth(245)
        self.list.currentRowChanged.connect(self._on_row_changed)
        splitter.addWidget(self.list)

        self.viewer = QTextBrowser(splitter)
        self.viewer.setObjectName("ImportHelpViewer")
        self.viewer.setOpenExternalLinks(False)
        splitter.addWidget(self.viewer)
        splitter.setSizes([260, 720])

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        close_button = buttons.button(QDialogButtonBox.StandardButton.Close)
        if close_button is not None:
            close_button.setText(t("common.close", "关闭"))
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

        if self.list.count():
            self.list.setCurrentRow(0)

    def _on_row_changed(self, row: int) -> None:
        if not (0 <= row < len(IMPORT_HELP_SPECS)):
            self.viewer.clear()
            return
        spec = IMPORT_HELP_SPECS[row]
        title = escape(spec.title(self._language))
        self.viewer.setHtml(
            f"<h2>{title}</h2>"
            f"<p><code>{escape(spec.import_type)}</code></p>"
            f"{spec.body(self._language)}"
        )
