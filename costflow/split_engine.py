"""Hierarchical 一级 / 二级 / 三级 row engine (item 1, bullets ①–⑭).

A record from ``Lark&Ramp_total`` may show up in the grid as either:
    * a single 无需拆分 row, or
    * a 一级 row plus N 二级 children, optionally with 三级 grandchildren.

The split is initially computed automatically on app start (``auto_split``)
based on the ``软件分析项目地址`` and ``软件分析COST CODE`` columns. Once
created, every operation goes through ``insert_child`` / ``delete_row`` /
``on_cell_changed`` so the invariants in user spec items ①–⑨ are preserved
and the SQLite ``split_rows`` table stays in sync.

Row id convention:
    L1:  "<rid>-L1"
    L2:  "<rid>-L2-<i>"
    L3:  "<rid>-L3-<i>-<j>"   where j is the L3 index within the parent L2

"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import amount_classifier as ac
from . import ui_colors
from .constants import EMPTY_PROJECT_LABEL, UNMATCHED_PROJECT_LABEL
from .cost_code import CostCodeIndex
from .project_map import ProjectIndex, ProjectMatch
from .schema import Record, split_multi_token
from .services.cost_code_utils import (
    original_expense_selection,
    source_cost_code_items,
    source_cost_code_labels,
)

# P3(增补15/16) 增量重识别 + un-sign 回退 总开关。默认开('1'); 置 "0" 退回原行为(align-only
# 不回退)做全量对照。同一 flag 管 re_recognize_flows 里 is_user_modified 自动码行在「合同被取消/
# 删除」时从 raw 重识别退回兄弟码(owner 2026-06-27 选 b·防卡在已取消合同码=承诺/实付双兄弟码双计)。
_INCREMENTAL_RECOG_RESPLIT = os.environ.get("COSTFLOW_INCREMENTAL_RECOG_RESPLIT", "1") != "0"

# 增补12 修(默认开; 置 "0" 退回原行为做对照): 重构(改项目/raw 码触发 rebuild_record_structure)会生成
# 全新 SplitRow(识别字段清空)。若某叶子先前有 state='user' 的**手改识别 Cost Code**, 重构后会被清掉 →
# 下次重识别按 raw 码自动覆盖 = owner「改了识别码、再改别的、识别码自己还原」(增补12 narrow·非报障)。
# 修=重构**前**按 (项目key, 裸 cost_code) 快照现有 state='user' 识别码 mark, 重构**后**仅对 (项目key,
# 裸码) **逐字精确命中**的新叶子 restamp(保守: 项目或裸码任一变即不套用→交回重识别, 绝不张冠李戴)。
# ★只动识别 mark 两列(recognized_cost_code / _state), 金额/项目/raw 列**零动作** → 财务字节 oracle 必过。
_PRESERVE_USER_RECOG_ACROSS_REBUILD = (
    os.environ.get("COSTFLOW_PRESERVE_USER_RECOG_ACROSS_REBUILD", "1") != "0"
)


# Row-type labels written into 流程拆分行 column.
# 方案甲(owner 2026-06-07): 一级行→流程行, 二级行→拆分项目行, 三级行→拆分科目行。
LABEL_NONE = "无需拆分行"
LABEL_L1 = "流程行"
LABEL_L2 = "拆分项目行"
LABEL_L3 = "拆分科目行"

# Background hex colors per row level (Phase 4.2 / item 1.⑩).
# 统一颜色设计语言：值集中在 costflow.ui_colors（这里保留 COLOR_* 名做向后兼容别名）。
COLOR_NONE = ui_colors.LEVEL_L0  # 无需拆分: white
COLOR_L1 = ui_colors.LEVEL_L1  # 一级: light blue
COLOR_L2 = ui_colors.LEVEL_L2  # 二级: light yellow
COLOR_L3 = ui_colors.LEVEL_L3  # 三级: light pink

# Cell warning red (item 1.②).
COLOR_WARN = ui_colors.WARN


# 流程详情(desc_details) 里的劳务措辞前缀，如 "6 days at"、"3 days 1h at"、
# "2h 40 min at"、"92 hours at"。去掉它即得到项目 token。
_LABOUR_AT_PREFIX = re.compile(
    r"(?i)^\s*\d[\d.\s]*(?:days?|hours?|hrs?|h|mins?|minutes?)\b.*?\bat\s+"
)


# 后缀式劳务措辞，如 "<项目> 9 hrs"、"<项目> 18 hours"、"<项目> 2 days"。去掉它即得项目 token。
_LABOUR_SUFFIX = re.compile(
    r"(?i)\s+\d+(?:\.\d+)?\s*"
    r"(?:days?|hours?|hrs?|h|mins?|minutes?|wks?|weeks?|months?|mons?)\s*$"
)


def _strip_labour_prefix(segment: str) -> str:
    """Drop a leading ``"N days/hours … at "`` labour phrase from a 流程详情
    segment, leaving just the project token (``"6 days at 1585"`` → ``"1585"``,
    ``"3 days 1h at 374 s"`` → ``"374 s"``). Returns the input unchanged when it
    has no such prefix (e.g. the segment already IS a clean project name)."""
    s = (segment or "").strip()
    m = _LABOUR_AT_PREFIX.match(s)
    return s[m.end() :].strip() if m else s


def _strip_labour_phrases(segment: str) -> str:
    """Strip BOTH the leading ``"N hrs at "`` prefix AND the trailing ``" 9 hrs"``
    suffix labour wording, leaving just the project token. ``desc_details`` uses
    either spelling (``"6 days at 1585"`` 前缀 / ``"1049 Woodland Ave 9 hrs"`` 后缀);
    both must reduce to the clean address so it matches an ``sw_project_addr`` token."""
    s = _strip_labour_prefix(segment)
    prev = None
    while prev != s:  # 可能 "<addr> 2 days 3 hrs" 连续后缀
        prev = s
        s = _LABOUR_SUFFIX.sub("", s).strip()
    return s


def project_name_from_detail(segment: str, l1_tokens: Sequence[str]) -> str:
    """Map a 流程详情 segment back to the canonical project name from
    ``sw_project_addr`` (the L1 row, item 1C).

    The frozen transformer already extracted clean project names into
    ``sw_project_addr`` (combining the Reason / Details / PROJECT columns), so
    that is the authoritative spelling. ``desc_details`` sometimes carries the
    same project wrapped in labour wording — either ``"N days at <project>"``
    (前缀) or ``"<project> N hrs"`` (后缀). Showing that raw text as the 拆分科目行
    project name both reads badly and breaks 项目筛选 exact-match (silently hiding
    the whole flow). We strip BOTH forms and match the remainder to an L1 token
    (case-insensitive exact). owner 铁律(2026-06-08): 拆分行项目名只能来自
    ``sw_project_addr`` —— 命中则返回该 L1 token; 实在匹配不上才回退到去措辞后的文本。"""
    stripped = _strip_labour_phrases(segment)
    sc = stripped.casefold()
    for tok in l1_tokens:
        if str(tok).strip().casefold() == sc:
            return str(tok).strip()
    return stripped or str(segment).strip()


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class SplitRow:
    row_id: str
    record_id: int
    parent_row_id: Optional[str]
    level: int  # 1, 2, or 3 (0 = unsplit, treated as level 1 visually)
    sort_order: int
    project_name: str = ""
    cost_code: str = ""
    split_amount: float = 0.0
    split_basis: str = ""
    warning_flags: List[str] = field(default_factory=list)
    is_user_modified: bool = False
    # Per-row project recognition (item 1C-2). Frozen MAPPING = recognized_project_id;
    # the 识别项目名称 column shows the master's CURRENT name for that id (live), so a
    # master rename auto-follows. recognized_project_name is a snapshot fallback for a
    # deleted id. State ∈ confirmed/suggested/ambiguous/unmatched ("" = not recognised /
    # an aggregate L1 row). Only level 0 / level 2 rows carry recognition.
    recognized_project_id: str = ""
    recognized_project_state: str = ""
    recognized_project_name: str = ""
    # Per-row cost-code recognition (动态成本大改造 M0). Frozen value = the bare
    # recognized_cost_code (canonical 科目释义 code, the join key for all rollups);
    # the 识别Cost Code column shows "code␠Description" looked up live from the
    # dict. recognized_cost_code_desc is a snapshot fallback. State mirrors the
    # project-recognition states (confirmed/suggested/ambiguous/unmatched/user).
    recognized_cost_code: str = ""
    recognized_cost_code_state: str = ""
    recognized_cost_code_desc: str = ""
    # Volatile metadata (not persisted):
    is_synthetic: bool = False  # True for the unsplit primary row
    split_dim: str = ""  # "project" | "cost_code" | "both" | "none"
    # 无流程成本(off-process cost): True 表示这是从「无流程成本」表合成的虚拟拆分行(不是 Lark/Ramp
    # 流程数据)。用于在 流程视角 / 合同匹配 / 拆分缓存持久化 处把它滤掉(它本就没有流程, 也无合同,
    # 也不该被写进 split_rows 表——每次从 OffProcessCostDAO 重建)。别复用 is_synthetic(那是未拆分主行)。
    contract_allocation: dict = field(default_factory=dict)
    is_off_process: bool = False

    @property
    def background(self) -> str:
        if self.level == 0:
            return COLOR_NONE
        if self.level == 1:
            return COLOR_L1
        if self.level == 2:
            return COLOR_L2
        return COLOR_L3

    @property
    def level_label(self) -> str:
        if self.level == 0:
            return LABEL_NONE
        if self.level == 1:
            return LABEL_L1
        if self.level == 2:
            return LABEL_L2
        return LABEL_L3


@dataclass
class Propagation:
    """One side-effect produced by ``on_cell_changed``.

    The grid uses ``op`` to decide whether to refresh a single cell, redraw
    rows, or show a warning popup.
    """

    op: str  # "update" | "delete" | "warn"
    row_id: str = ""
    column: str = ""
    value: str = ""
    message: str = ""
    message_key: str = ""
    message_params: dict[str, object] = field(default_factory=dict)


@dataclass
class Issue:
    row_id: str
    message: str


@dataclass
class RestructureResult:
    """识别项目名称多选重构(S2)的结果摘要。"""

    record_id: int
    changed: bool = False
    warnings: List[str] = field(default_factory=list)


@dataclass
class ReceiptSplitResult:
    """一键小票拆分(req1)的结果: 成不成 / 生成几行 / 锚定总额 / 余额 / 失败原因。"""

    record_id: int
    ok: bool = False
    leaf_count: int = 0
    total: float = 0.0
    remainder: float = 0.0
    reason: str = ""


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class SplitEngine:
    """Manages the hierarchical splits for all records.

    Attributes:
        rows_by_record: ordered list of ``SplitRow`` per record_id.
        all_rows: flat dict ``row_id -> SplitRow`` for O(1) lookup.
    """

    def __init__(
        self,
        project_index: ProjectIndex,
        cost_code_index: CostCodeIndex,
        warn_callback: Optional[Callable[[str], None]] = None,
    ):
        self.project_index = project_index
        self.cost_code_index = cost_code_index
        self.rows_by_record: Dict[int, List[SplitRow]] = {}
        self.all_rows: Dict[str, SplitRow] = {}
        self.warn_callback = warn_callback or (lambda msg: None)
        self._project_resolver = None  # lazily built ProjectResolver (item 1C-2)
        self._source_project_index = None
        self._source_project_resolver = None
        # 合同口径(owner 2026-06-20): 已签合同索引。非 None 时, 识别叶子码后按「同二级 + 识别供应商名称
        # 匹配」向合同对齐(_align_to_contract)。None ⇒ 识别行为与本批落地前完全一致(零改变)。
        self.contract_index = None

    def set_contract_index(self, contract_index) -> None:
        """注入/刷新已签合同索引(ContractIndex)。台账变了重建后调本方法即可重对齐(配合 re_recognize_flows)。"""
        self.contract_index = contract_index
        self._bound_original_scopes = {
            pid.removeprefix("raw:") for assessment in getattr(contract_index, "source_eligibilities", ())
            for pid in assessment.contract.projects if pid.startswith("raw:")
        }
        if self._bound_original_scopes:
            for index in (self.project_index, self._source_project_index):
                if index is not None:
                    index.bind_original_scopes(sorted(self._bound_original_scopes))

    def set_source_project_index(self, project_index) -> None:
        """Bind actual master UIDs for original-form rows in a mixed legacy batch."""
        from .project_map import ProjectResolver

        self._source_project_index = project_index
        self._source_project_resolver = ProjectResolver(project_index)

    # ---- recognition (item 1C-2) ------------------------------------------
    def _ensure_project_resolver(self):
        if self._project_resolver is None:
            from .project_map import ProjectResolver

            self._project_resolver = ProjectResolver(self.project_index)
        return self._project_resolver

    def _recognize_row(self, row: SplitRow, *, declared_doors=()) -> None:
        """Recognize a 无需拆分行(level 0) / 二级行(level 2)'s split project name
        against the master Project list and stamp the FROZEN mapping (id/state)
        + a snapshot name. L1 aggregate rows are not recognised. The displayed
        识别项目名称 is looked up live by id in the presenter, so a master rename
        follows automatically; the snapshot is the fallback when the id is gone."""
        if row.level not in (0, 3):
            return
        from .project_map import recognize_split_project

        rec = recognize_split_project(self._ensure_project_resolver(), row.project_name)
        # The full item established a job site. Its shortened label alone
        # cannot prove that fact again when more than one street is possible.
        if not rec.project_id and not rec.project_name and rec.state != "ignored" and row.project_name in declared_doors:
            rec.project_name = row.project_name
        row.recognized_project_id = rec.project_id or ""
        row.recognized_project_state = rec.state or ""
        if not rec.project_id and rec.project_name and rec.state != "ignored":
            row.project_name = rec.project_name
        row.recognized_project_name = rec.project_name

    def _recognize_cost_code_row(self, row: SplitRow, record=None) -> None:
        """识别取数叶子(level 0 / 3)的 Cost Code（动态成本大改造 M1）。

        码优先(row.cost_code 命中「科目释义」字典) → 否则按流程详情(desc_*)模糊 →
        否则 unmatched。冻结裸码到 ``recognized_cost_code``(后续所有汇总/匹配的 join 键);
        展示由 presenter 取 "code␠Description"，D3 未识别时 presenter 保留原码并标黄。
        L1 汇总行不识别。"""
        if row.level not in (0, 3):
            return
        # bug#4(owner 铁律「用户改过的成本码永不被重识别覆盖」·全软件 defense-in-depth): 用户显式识别的码
        # (state='user')冻结, **任何**调用方(含 _restamp_recognized_after_restructure 等非 re_recognize_flows
        # 路径)都不得就地重识别覆盖。re_recognize_flows 已在外层守(356), 此为入口兜底。per-cell: 仅认
        # state=='user'(不认 is_user_modified——改金额没碰成本码 cell)。_restamp 的行是重构新建(state 空)→
        # 不命中本闸 → 照常识别后再按 user_codes 盖章, 行为不变。
        if (getattr(row, "recognized_cost_code_state", "") or "") == "user":
            return
        from .services.budget_recognition import recognize_split_cost_code

        detail = ""
        if record is not None:
            detail = " ".join(
                str(record.get(k) or "") for k in ("desc_details", "desc_reason", "desc_project")
            )
            entry_amounts = split_multi_token(record.get("flow_split_amount"))
            if len(entry_amounts) <= 1 and record.get("source_key") == "ramp":
                from .integrations.ramp_line_evidence import ramp_work

                detail = ramp_work(record.derived.get("original_source") or record.raw, detail)
            if row.level == 3 and len(entry_amounts) >= 2:
                # Generated leaf IDs retain source position across sorting and
                # re-recognition. Never use the parent description for an item.
                suffix = str(row.row_id).rsplit("-L3-", 1)[-1]
                entry_index = int(suffix) if suffix.isdecimal() else -1
                descriptions = str(record.get("desc_details") or "").split("|")
                if (len(descriptions) != len(entry_amounts)
                        and str(record.get("flow_type") or "").startswith("Payment")):
                    # The frozen Payment adapter stores item reasons in this
                    # field. Accept only a complete positional list, keeping
                    # source text intact and never borrowing a parent reason.
                    descriptions = str(record.get("desc_reason") or "").split("|")
                detail = (
                    descriptions[entry_index].strip()
                    if len(descriptions) == len(entry_amounts)
                    and 0 <= entry_index < len(descriptions)
                    else ""
                )
        code_input = row.cost_code
        if record is not None and code_input:
            # Split rows store numeric tokens. Preserve the matching source
            # caption for retired-code recovery without borrowing a sibling.
            labels = source_cost_code_labels(record.get("sw_cost_code"))
            captions = {label for label in labels if source_cost_code_items(label) == [code_input]}
            if len(captions) == 1:
                code_input = captions.pop()
        context = {"supplier": record.get("payee") or ""} if record is not None else {}
        code, desc_zh, state = recognize_split_cost_code(code_input, detail, self.cost_code_index,
                                                        expense_context=context)
        if not code and self.cost_code_index is not None:
            original, caption = original_expense_selection(code_input)
            if original:
                code, desc_zh, state = original, caption, "original"
        row.recognized_cost_code = code
        row.recognized_cost_code_desc = desc_zh
        row.recognized_cost_code_state = state
        self._align_to_contract(row, record)

    @staticmethod
    def _has_source_selection(row: SplitRow, record) -> bool:
        """Protect a labeled choice. Bare legacy codes retain signed-contract alignment."""
        from .services.cost_code_utils import source_has_code

        raw = (getattr(record, "derived", None) or {}).get("original_source") or getattr(record, "raw", {})
        token = source_cost_code_items(row.cost_code)
        if len(token) != 1 or not source_has_code(token[0]):
            return False
        return any(source_cost_code_items(label) == token and label.strip() != token[0]
                   for label in source_cost_code_labels(raw.get("sw_cost_code")))

    def _contract_hit_for_row(self, row: SplitRow, record=None):
        """P3-3b: 按 ``_align_to_contract`` **同一口径**找该行当前码对应的已签合同(``RecognizedContract``)
        或 ``None``。抽出供 ``re_recognize_flows`` 判定「该行的合同是否仍签着」——决定 is_user_modified
        自动码行是维持 align-only(有签约) 还是从 raw 重识别退回兄弟码(已 un-sign/删除)。

        与对齐完全同一路径(同 vk 基准 / 同 ``ci.align``), 故「有 hit」恒等价于「对齐会把码归到合同」、
        「无 hit」恒等价于「无可对齐合同」(含合同被取消/删除使该 section 不再有签约)。state=='user'
        显式行不在此判定内(调用方已先跳过)。"""
        ci = self.contract_index
        if getattr(ci, "source_mode", False) or row.contract_allocation or self._has_source_selection(row, record):
            return None
        if ci is None:
            return None
        code = str(row.recognized_cost_code or "").strip()
        if len(code.split("-")) != 3:
            return None  # 非标准三段码 → 不参与对齐
        derived = (getattr(record, "derived", None) or {}) if record is not None else {}
        vid = str(derived.get("recognized_vendor_id") or "")
        vname = str(derived.get("recognized_vendor_name") or "")
        if (not vname and record is not None and derived.get("recognized_vendor_state") != "user"
                and derived.get("recognized_vendor_method") != "invalid_payee"
                and not derived.get("vendor_recognition_schema_version")):
            try:
                vname = str(record.get("payee") or "")
            except Exception:  # noqa: BLE001
                vname = ""
        from .services.contract_matching import _norm

        vk = vid or (_norm(vname) if vname else "")  # 与 ContractIndex.vendor_key 同基准
        if not vk:
            return None  # 无收款单位 → 无法匹配 → 各算各的
        return ci.align(str(getattr(row, "recognized_project_name", "") or ""), code, vk)

    def _align_to_contract(self, row: SplitRow, record=None) -> None:
        """流程识别码「向合同对齐」(owner 2026-06-20, 防虚高)。

        流程识别码=叶子(如 06-11-0020), 同二级 section `06-11` 下有**已签合同**且**流程识别供应商名称
        == 合同识别供应商名称** → 把识别码调成合同的叶子码(06-11-0030)、归该合同。**供应商名称是硬前提**:
        不匹配/多张/无收款单位 → 不调(各算各的)。**手改过的识别码绝不自动调**(接安全阀, 不戳 'user')。
        contract_index 为 None ⇒ 不动(零改变)。"""
        ci = self.contract_index
        if ci is None:
            return
        if row.recognized_cost_code_state in {"user", "original"}:
            return  # 安全阀: 仅当用户**显式**设过此 Cost Code(state=='user')才冻结对齐(WYSIWYG: 尊重
            # 显式选择)。因别的字段(项目/金额)被改而 is_user_modified、但 Cost Code 仍是 auto 的行, 其码
            # 应继续向合同对齐——否则它停在与合同不同的兄弟码上, 承诺与实付落两个键被 max 各算一次 = 双计
            # (审计 #1, 2026-06-21; 与 owner「显性所算」一致: auto 码该归合同, 唯独用户显式码不动)。
        code = str(row.recognized_cost_code or "").strip()
        hit = self._contract_hit_for_row(row, record)
        if hit is not None and hit.leaf_code and hit.leaf_code != code:
            row.recognized_cost_code = hit.leaf_code
            ent = self.cost_code_index.get(hit.leaf_code)
            if ent is not None and getattr(ent, "desc_zh", ""):
                row.recognized_cost_code_desc = ent.desc_zh
            # state 保持 auto(confirmed/suggested), 绝不戳 'user' → 仍可重算/重对齐

    def re_recognize_flows(self, records_by_id=None) -> int:
        """用当前 ``cost_code_index`` 就地重识别所有【非手改】叶子行(level 0/3)的 Cost Code（不重拆）。

        owner 2026-06-18 #6「真重算」: 旧「快速重算」只刷派生缓存、**不重识别流程** → 工人/科目/费用类别
        视角的识别 Cost Code 不更新(只有重导科目释义重建引擎才更新, owner 误以为「重算是假的」)。
        本方法对现存拆分行用当前字典就地重识别, 秒级生效、无需重拆/重开软件。

        **跳过手改行**(``is_user_modified`` 或 ``recognized_cost_code_state=='user'``, 沿用编辑安全阀,
        绝不覆盖人工识别/人工改的 Cost Code)。``records_by_id`` = ``{record_id: record}`` 供模糊兜底
        取流程详情(缺则只按裸码识别)。返回改动行数。"""
        records_by_id = records_by_id or {}
        changed = 0
        changed_rids: set = (
            set()
        )  # 审计 A2: 供调用方持久化这些 record 的拆分行(否则 DB 留旧码→合计双计)
        for rid, rows in self.rows_by_record.items():
            record = records_by_id.get(rid)
            for row in rows:
                if row.level not in (0, 3):
                    continue
                if row.recognized_cost_code_state == "user":
                    continue  # 用户显式识别的 Cost Code 冻结, 绝不覆盖
                before = row.recognized_cost_code
                # ★P3 MED③(增补15)+ warning_flags(实测补漏): 持久化判据须纳入 (code, state, desc,
                # warning_flags) ——否则「仅 desc 变」(字典改了同码中文描述, code 不变)或「unknown_cost_code
                # 黄旗随字典增删」不记入 changed_rids → DB 不落 → 增量路与全量重拆字节分歧。code 计数仍只
                # 算 code 变(供调用方日志/返回, 行为不变)。
                before_state = row.recognized_cost_code_state
                before_desc = row.recognized_cost_code_desc
                before_flags = list(row.warning_flags or [])
                if row.is_user_modified and not self._has_source_selection(row, record):
                    # 行因别字段(项目/金额)被改而冻结, 但 Cost Code 仍是 auto。
                    # 默认(有签约): **只向合同对齐**(防双计, 审计 #1)——不从原始码重识别, 不动用户已审过
                    # 这行的其它识别。这维持落地前现状(对齐把码归回合同叶子码)。
                    # ★P3-3b(owner 2026-06-27 选 b·防卡在已取消合同码): 当该行的合同被**取消/删除**
                    # (``_contract_hit_for_row`` 返 None = 该 section 不再有签约) → 仅此时从 raw 重识别退回
                    # 兄弟码, 否则它永远停在已失效的旧合同叶子码上 → 承诺(已无)与实付落两键被 max 双计/旧
                    # 数据。**绝不破审计 #1**: 有签约时 hit≠None → 走 align-only(与原行为字节一致), 只有真
                    # un-sign 才退回。``_recognize_cost_code_row`` 内部仍会再 align 一次(无签约→停 raw 兄弟码)。
                    if (
                        _INCREMENTAL_RECOG_RESPLIT
                        and self.contract_index is not None
                        and self._contract_hit_for_row(row, record) is None
                    ):
                        self._recognize_cost_code_row(row, record)
                    else:
                        self._align_to_contract(row, record)
                else:
                    self._recognize_cost_code_row(row, record)
                # ★unknown_cost_code 黄旗依赖字典(裸 cost_code 是否在 cost_code_index): 字典增删该码会让
                # 黄旗出现/消失。全量重拆(auto_split)对每个**非冻结**叶子现算这旗, 故增量也须**清旧旗 +
                # 按当前字典重标**(与 on_cell_changed cost_code 路同款), 否则增量保留旧旗 ≠ 全量。
                # **仅对 not is_user_modified 行重标**: 全量重拆把 is_user_modified 整记录冻结(保留 DB 旧
                # 行不重建), 其黄旗也不重算; 故增量对手改行同样不动黄旗, 两路才字节一致。
                if not row.is_user_modified:
                    row.warning_flags = [
                        f for f in (row.warning_flags or []) if f != "unknown_cost_code"
                    ]
                    self._mark_unknown_cost_codes(row)
                if row.recognized_cost_code != before:
                    changed += 1
                if (
                    row.recognized_cost_code != before
                    or row.recognized_cost_code_state != before_state
                    or row.recognized_cost_code_desc != before_desc
                    or list(row.warning_flags or []) != before_flags
                ):
                    changed_rids.add(
                        rid
                    )  # 码/态/描述任一变 → 该 record 落库(与全量重拆 DB 字节对齐)
        # 本次实际改了码/态/描述的 record 集合, 供控制器 _v2_persist_split_records 落库(成本汇总/合计走 DB 读码)。
        self.last_realigned_record_ids = changed_rids
        return changed

    def set_recognized_project(self, row_id: str, name: str) -> Optional["SplitRow"]:
        """人工确认/修改 一个 无需拆分行(0)/二级行(2) 的识别项目名称（item 1C-2 S1）。

        把用户输入/选择的名字解析到主数据项目：命中则记录冻结的 ``recognized_project_id``
        （展示名随主数据改名自动跟随）；未命中则存字面名。无论解析置信度如何，state 记为
        ``"user"``（人工确认、冻结、不再标黄）。并标记整行 ``is_user_modified``——沿用手动
        编辑安全阀：用户碰过的行整体受保护、不被自动重拆/重识别覆盖。L1 汇总行不识别。
        """
        row = self.all_rows.get(row_id)
        if row is None or row.level not in (0, 3):
            return None
        clean = str(name or "").strip()
        project_id = ""
        display = clean
        if clean:
            res = self._resolve_pick(clean)
            if res and res.project_id:
                project_id = res.project_id
                display = res.project_name or clean
        row.recognized_project_id = project_id
        row.recognized_project_name = display
        row.recognized_project_state = "user"
        row.is_user_modified = True
        return row

    # ---- 识别Cost Code 编辑（动态成本大改造 M1b）-------------------------
    def _set_recognized_project_uid(self, row_id: str, project_id: str) -> Optional["SplitRow"]:
        """Carry an already-frozen hidden project UID during internal rebuilds."""
        row = self.all_rows.get(row_id)
        if row is None or row.level not in (0, 3):
            return None
        project = self.project_index.by_id.get(str(project_id or "").strip().upper())
        if project is None:
            return None
        row.recognized_project_id = project.project_id
        row.recognized_project_name = project.name or row.project_name or ""
        row.recognized_project_state = "user"
        row.is_user_modified = True
        return row

    def _set_recognized_project_from_rebuild_pick(
        self, row_id: str, pick: str
    ) -> Optional["SplitRow"]:
        if self._set_recognized_project_uid(row_id, pick) is not None:
            return self.all_rows.get(row_id)
        return self.set_recognized_project(row_id, pick)

    def set_recognized_cost_code(self, row_id: str, picked) -> Optional["SplitRow"]:
        """人工确认/修改 一个取数叶子(L0/L3)的识别Cost Code（单选·重贴标签）。

        把下拉选项("code␠Description" 或裸码)解析到「科目释义」字典裸码：命中记
        ``recognized_cost_code`` + 中文描述快照，``state="user"``，并标 ``is_user_modified``
        (安全阀, 整行受保护)。**不改 raw ``cost_code``**——保留原始来源以供核对。L1 不识别。"""
        row = self.all_rows.get(row_id)
        if row is None or row.level not in (0, 3):
            return None
        clean = str(picked or "").strip()
        code = ""
        desc = ""
        if clean:
            entry = self.cost_code_index.get(clean)
            if entry is not None:
                code, desc = entry.code, entry.desc_zh
            else:
                code = clean
        row.recognized_cost_code = code
        row.recognized_cost_code_desc = desc
        row.recognized_cost_code_state = "user"
        row.is_user_modified = True
        return row

    def _resolve_cost_code_picks(self, picks) -> List[str]:
        """下拉值(str 'a|b' 或列表, 元素为 'code␠desc' 或裸码) → 去重保序的裸码列表。"""
        items = picks.split("|") if isinstance(picks, str) else list(picks or [])
        out: List[str] = []
        for it in items:
            s = str(it or "").strip()
            if not s:
                continue
            entry = self.cost_code_index.get(s)
            out.append(entry.code if entry is not None else s)
        return list(dict.fromkeys(out))

    def _restamp_recognized_after_restructure(self, record_id: int, user_codes, record) -> None:
        """重构后给取数叶子(L0/L3)重新识别 Cost Code：用户点选的码标 user(粘性紫)，
        其余按 cost_code 自动识别(confirmed)。重构会生成全新 SplitRow(识别字段清空)，故须重填。"""
        user_set = {str(c).strip() for c in (user_codes or []) if str(c).strip()}
        for r in self.rows_by_record.get(record_id, []):
            if r.level not in (0, 3):
                continue
            self._recognize_cost_code_row(r, record)  # 按 cost_code 码优先自动识别
            # 用裸识别码与用户点选集比对(raw cost_code 可能是 combined 形式), 命中即标 user。
            if str(r.recognized_cost_code or "").strip() in user_set:
                r.recognized_cost_code_state = "user"

    def apply_recognized_cost_codes(self, row_id: str, picks, record=None) -> "RestructureResult":
        """识别Cost Code 编辑统一分派（动态成本大改造 M1b）。

        D5: 多选行为与「流程Cost Code」完全一致。
          * 单选 → ``set_recognized_cost_code`` 只重贴识别码(不动 raw cost_code)；
          * 多选 → 复用 ``apply_cost_codes`` 的按码拆行重构，再给取数叶子重填识别码
            (用户点选的标 user)。
        """
        row = self.all_rows.get(row_id)
        if row is None:
            return RestructureResult(record_id=-1)
        rid = row.record_id
        raw_items = picks.split("|") if isinstance(picks, str) else list(picks or [])
        codes = self._resolve_cost_code_picks(raw_items)
        if len(codes) <= 1:
            self.set_recognized_cost_code(row_id, raw_items[0] if raw_items else "")
            return RestructureResult(record_id=rid, changed=True)
        result = self.apply_cost_codes(row_id, raw_items, record)
        self._restamp_recognized_after_restructure(rid, codes, record)
        return result

    # ---- S2 识别多选重构：纯函数(无 Qt/DB，易测) ---------------------------
    @staticmethod
    def _equal_split(total, n: int) -> List[float]:
        """把 total 平均分成 n 份(各保留 2 位)，末位吃舍入余数，使和恒=round(total,2)。"""
        if n <= 0:
            return []
        total = round(float(total or 0.0), 2)
        each = round(total / n, 2)
        out = [each] * n
        out[-1] = round(total - each * (n - 1), 2)
        return out

    @staticmethod
    def _prior_basis_is_calc(children) -> bool:
        """L1 视为「分析计算」当且仅当其有子行且每条子行依据都是 BASIS_CALC(分析计算拆分)。"""
        kids = list(children or [])
        return bool(kids) and all((c.split_basis or "") == ac.BASIS_CALC for c in kids)

    @staticmethod
    def _normalize_picks(picks) -> List[str]:
        """规范化用户多选项目：按 | 切、去空白、去重保序、丢弃合成标签(空/无法对应)。
        每个 pick 仍保留下拉原串(可能是 "Number␠␠Name")，由调用方按名称解析。"""
        if isinstance(picks, str):
            picks = [picks]
        drop = {EMPTY_PROJECT_LABEL, UNMATCHED_PROJECT_LABEL}
        out: List[str] = []
        for p in picks or ():
            for tok in str(p).split("|"):
                t = tok.strip()
                if t and t not in drop and t not in out:
                    out.append(t)
        return out

    def _resolve_pick(self, pick: str):
        """解析一个用户选择的项目串 → ProjectResolution。

        下拉显示可以带编号前缀("Number  Name"), 但编号不参与业务识别；整串不中时只用名称段重试。
        """
        resolver = self._ensure_project_resolver()
        _head, sep, rest = str(pick or "").partition("  ")
        if sep and rest.strip():
            by_name = resolver.resolve_token(rest.strip())
            if by_name and by_name.project_id:
                return by_name
        res = resolver.resolve_token(pick)
        if res and res.project_id:
            return res
        return res

    def _pick_clean_name(self, pick: str) -> str:
        """项目显示名(用于 SplitRow.project_name)：命中主数据→主数据名；否则去掉
        可能的 "ID  " 前缀后的字面名。"""
        res = self._resolve_pick(pick)
        if res and res.project_id and res.project_name:
            return res.project_name
        _head, sep, rest = str(pick or "").partition("  ")
        return rest.strip() if (sep and rest.strip()) else str(pick or "").strip()

    # ---- S2 识别多选重构：结构变更入口 ------------------------------------
    def apply_recognized_projects(self, row_id: str, picks, record=None) -> RestructureResult:
        """方案甲: 按用户在「识别项目名称」列的选择重构拆分(项目维度)。
          - 拆分科目行(L3): 项目识别在父拆分项目行 → 本行不接(no-op)。
          - 拆分项目行(L2): 单选 → 改本分支项目(re-attach, 子科目行项目名跟随)。
          - 无需拆分行(L0): 选1 → set_recognized_project(原地); 选≥2 → 展开为嵌套(每项目1条
            拆分项目行, 各挂1条共享码拆分科目行, 流程金额平均分 + 标红)。
          - 流程行(L1): 选1 → 合并回无需拆分行; 选≥2 → 增/减项目(owner 金额矩阵)。
        ``record`` 提供流程金额 record.get("amount")。
        """
        row = self.all_rows.get(row_id)
        if row is None:
            return RestructureResult(record_id=-1)
        rid = row.record_id
        names = self._normalize_picks(picks)
        if row.level == 3:
            # 两层: 拆分科目行(叶子)单选**只改识别项目名称**(每行独立, 不联动兄弟)。
            # ★铁律(owner 2026-06-22): 「流程项目名称」(project_name)= 原始流程数据, 改识别**绝不能**
            #   动它。历史上这里曾顺手 `row.project_name = 识别名` → 编辑识别项目名称时流程项目名称
            #   跟着变(owner 报障)。删掉该赋值: set_recognized_project 只落 recognized_project_*,
            #   project_name 保持源流水原值。(set_recognized_project 内部已置 is_user_modified=True。)
            if names:
                self.set_recognized_project(row.row_id, names[0])
                self._recompute_aggregate(rid)
            return RestructureResult(record_id=rid, changed=bool(names))
        if row.level == 2:
            # 遗留拆分项目行(两层 auto_split 不再产生): 改本分支项目, 子叶子跟随。
            if names:
                self._reattach_l2_project(row, names[0])
            return RestructureResult(record_id=rid, changed=bool(names))
        if row.level == 0:
            if len(names) <= 1:
                self.set_recognized_project(row_id, names[0] if names else "")
                return RestructureResult(record_id=rid, changed=True)
            total = (
                ac._to_float(record.get("amount"))
                if record is not None
                else float(row.split_amount or 0.0)
            )
            branches = self._equal_project_branches(names, total, row.cost_code)
            self.rebuild_record_structure(rid, branches)
            return RestructureResult(record_id=rid, changed=True)
        if row.level == 1:
            return self._apply_l1_projects(row, names, record)
        return RestructureResult(record_id=rid, changed=False)

    def _reattach_l2_project(self, l2: SplitRow, pick: str) -> None:
        """拆分项目行单选改项目: 改本分支项目名+识别(state=user), 子拆分科目行项目名跟随, 上卷。"""
        clean = self._pick_clean_name(pick)
        l2.project_name = clean
        l2.is_user_modified = True
        for r in self.rows_by_record.get(l2.record_id, []):
            if r.parent_row_id == l2.row_id:
                r.project_name = clean
                r.is_user_modified = True
        self.set_recognized_project(l2.row_id, pick)
        self._recompute_aggregate(l2.record_id)

    def _equal_project_branches(self, names: List[str], total, shared_code: str):
        """构造"每项目平均分总额、各挂1条共享码拆分科目行(标红)"的 branches。"""
        clean = [self._pick_clean_name(p) for p in names]
        shares = self._equal_split(total, len(names))
        return [
            {
                "name": clean[i],
                "pick": pick,
                "codes": [(shared_code, shares[i], ac.BASIS_AVERAGE, ["amount_assumed_average"])],
            }
            for i, pick in enumerate(names)
        ]

    def _user_recog_key(self, row) -> tuple:
        """(项目key, 裸 cost_code) 稳定配对键 —— 项目用冻结 ``recognized_project_id`` 否则项目名 casefold
        (同 :meth:`_kid_key` 口径), 成本码用裸 ``cost_code``(strip)。重构前后用它对齐"同一片叶子"。"""
        proj = (
            getattr(row, "recognized_project_id", "")
            or (getattr(row, "project_name", "") or "").strip().casefold()
        )
        code = (getattr(row, "cost_code", "") or "").strip()
        return (proj, code)

    def _snapshot_user_recog_marks(self, record_id: int) -> dict:
        """重构前: 快照该流程现有取数叶子(L0/L3)中 ``state='user'`` 的手改识别 Cost Code,
        键 = (项目key, 裸码)。空快照(没有任何手改识别码)→ {} → 后续 restamp 为 no-op。

        ★冲突保守(对抗审查 Finding#1): 若两片叶子 (项目key,裸码) **相同**却手改成**不同**识别码
        (手动插入重复行可造成), 映射到重构后哪片叶子有歧义 → **不猜, 整个键丢弃**(交回重识别),
        绝不用 dict 末位胜出去任意挑一个。相同键+相同码=无歧义, 保留。"""
        snap: dict = {}
        ambiguous: set = set()
        for r in self.rows_by_record.get(record_id, []) or []:
            if getattr(r, "level", None) not in (0, 3):
                continue
            if (getattr(r, "recognized_cost_code_state", "") or "") != "user":
                continue
            rc = (getattr(r, "recognized_cost_code", "") or "").strip()
            if not rc:
                continue
            key = self._user_recog_key(r)
            if key in snap and snap[key] != rc:
                ambiguous.add(key)
            else:
                snap[key] = rc
        for k in ambiguous:
            snap.pop(k, None)
        return snap

    def _restamp_preexisting_user_recog(self, record_id: int, snapshot: dict) -> None:
        """重构后: 仅对 (项目key, 裸码) **逐字精确命中**快照的新叶子 restamp 旧手改识别码(state='user')。
        保守 —— 项目或裸码任一变即不命中 → 交回重识别(绝不张冠李戴); 且只在新叶子识别码**仍空**(没被本次
        编辑显式赋值)时套用, 不覆盖本次编辑的新识别。只动识别 mark 两列, 金额/项目/raw 零动作。"""
        if not snapshot:
            return
        for r in self.rows_by_record.get(record_id, []) or []:
            if getattr(r, "level", None) not in (0, 3):
                continue
            rc = snapshot.get(self._user_recog_key(r))
            if rc and not (getattr(r, "recognized_cost_code", "") or "").strip():
                r.recognized_cost_code = rc
                r.recognized_cost_code_state = "user"

    def rebuild_record_structure(self, record_id: int, branches) -> None:
        """两层中枢: 按 branches 重建一条流程(编辑路径与 auto_split 同构)。
        branches: [{"name":项目显示名, "pick":识别串, "codes":[(code,amount,basis,flags)]}]。
        1项目且≤1科目 → 无需拆分行(L0); 否则 流程行 → 平铺拆分科目行(每 branch 的每 code 一条
        叶子, 自带项目+识别)。全部 is_user_modified。"""
        rid = record_id
        branches = [b for b in (branches or []) if b]
        if not branches:
            return
        # 增补12 修(flag-gated): 重构会清空识别字段。先快照该流程现有 state='user' 手改识别码,
        # 重建后对 (项目key,裸码) 精确命中的新叶子 restamp(保守, 防"改项目/raw码后手改识别码自己还原")。
        _recog_snap = (
            self._snapshot_user_recog_marks(rid) if _PRESERVE_USER_RECOG_ACROSS_REBUILD else {}
        )
        # 收敛: 单项目且≤1科目 → 无需拆分行(L0)。
        if len(branches) == 1 and len(branches[0].get("codes") or []) <= 1:
            b = branches[0]
            codes = b.get("codes") or []
            code, amt, basis, flags = codes[0] if codes else ("", 0.0, "", [])
            l0 = SplitRow(
                row_id=f"{rid}-L1",
                record_id=rid,
                parent_row_id=None,
                level=0,
                sort_order=0,
                project_name=b["name"],
                cost_code=code,
                split_amount=amt,
                split_basis=basis,
                warning_flags=list(flags),
                is_synthetic=True,
                split_dim="none",
                is_user_modified=True,
            )
            self._mark_unknown_cost_codes(l0)
            self._install(rid, [l0])
            self._set_recognized_project_from_rebuild_pick(l0.row_id, b["pick"])
            self._restamp_preexisting_user_recog(rid, _recog_snap)
            return
        # 两层: 流程行 → 每 branch 的每 code 一条拆分科目行(叶子, 自带项目+识别)。
        l1 = SplitRow(
            row_id=f"{rid}-L1",
            record_id=rid,
            parent_row_id=None,
            level=1,
            sort_order=0,
            split_dim="project",
            is_user_modified=True,
        )
        children = [l1]
        leaf_picks = []  # (leaf_row_id, pick) 待识别
        for b in branches:
            codes = b.get("codes") or []
            entries = codes if codes else [("", float(b.get("amount") or 0.0), "", [])]
            for code, amt, basis, flags in entries:
                leaf = SplitRow(
                    row_id=f"{rid}-L3-{len(children) - 1}",
                    record_id=rid,
                    parent_row_id=l1.row_id,
                    level=3,
                    sort_order=len(children),
                    project_name=b["name"],
                    cost_code=code,
                    split_amount=amt,
                    split_basis=basis,
                    warning_flags=list(flags),
                    is_user_modified=True,
                )
                self._mark_unknown_cost_codes(leaf)
                children.append(leaf)
                leaf_picks.append((leaf.row_id, b["pick"]))
        leaves = [c for c in children if c.level == 3]
        l1.split_amount = round(sum(c.split_amount for c in leaves), 2)
        l1.project_name = " | ".join(
            dict.fromkeys(c.project_name for c in leaves if c.project_name)
        )
        l1.cost_code = " | ".join(dict.fromkeys(c.cost_code for c in leaves if c.cost_code))
        self._install(rid, children)
        for leaf_id, pick in leaf_picks:
            self._set_recognized_project_from_rebuild_pick(leaf_id, pick)
        self._restamp_preexisting_user_recog(rid, _recog_snap)

    @staticmethod
    def _kid_key(kid: SplitRow) -> str:
        """二级行的配对键：优先冻结的 recognized_project_id，否则项目名(casefold)。"""
        return kid.recognized_project_id or (kid.project_name or "").strip().casefold()

    def _resolve_picks_for_l1(self, names: List[str]):
        """[(clean_name, project_id, key, pick), ...]。key 与 _kid_key 同口径用于增/减对账。"""
        out = []
        for pick in names:
            res = self._resolve_pick(pick)
            pid = res.project_id if (res and res.project_id) else ""
            cname = res.project_name if pid else self._pick_clean_name(pick)
            key = pid or cname.strip().casefold()
            out.append((cname, pid, key, pick))
        return out

    def _record_leaf_rows(self, rid: int) -> List[SplitRow]:
        """某流程的取数叶子(无子行的行)。"""
        rows = self.rows_by_record.get(rid, [])
        parent_ids = {r.parent_row_id for r in rows if r.parent_row_id}
        return [r for r in rows if r.row_id not in parent_ids]

    @staticmethod
    def _l1_shared_code(l1: SplitRow) -> str:
        toks = split_multi_token(l1.cost_code)
        return toks[0] if toks else ""

    def _branch_codes(self, l2: SplitRow):
        """某拆分项目行当前的科目明细 [(code, amt, basis, flags)]: 取其拆分科目行(L3);
        叶子L2(无科目行) 用自身。"""
        kids = [
            r for r in self.rows_by_record.get(l2.record_id, []) if r.parent_row_id == l2.row_id
        ]
        if kids:
            return [
                (
                    k.cost_code,
                    float(k.split_amount or 0.0),
                    k.split_basis or "",
                    list(k.warning_flags or []),
                )
                for k in kids
            ]
        return [
            (
                l2.cost_code,
                float(l2.split_amount or 0.0),
                l2.split_basis or "",
                list(l2.warning_flags or []),
            )
        ]

    @staticmethod
    def _group_codes(leaves):
        """一个项目(其取数叶子集)的科目明细 [(code, amt, basis, flags)]。两层版 _branch_codes。"""
        return [
            (
                lf.cost_code,
                float(lf.split_amount or 0.0),
                lf.split_basis or "",
                list(lf.warning_flags or []),
            )
            for lf in leaves
        ]

    def _apply_l1_projects(self, l1: SplitRow, names: List[str], record=None) -> RestructureResult:
        """流程行(L1)按用户多选重构项目集(owner 金额矩阵, 方案甲嵌套)：
        选 1 → 合并回无需拆分行(L0)、拆分金额=流程金额。
        选 ≥2 → 与当前拆分项目行集对账(经 rebuild_record_structure 落地)：
          有移除 → 流程总额在新项目集上重新平均分(项目内按现有科目集等分) + 标红。
          仅新增且原全为"分析计算" → 保留原科目明细金额、新增项目=0 元 + 标红待填。
          否则(任一平均) → 全部重新平均分 + 标红。
        """
        rid = l1.record_id
        resolved = self._resolve_picks_for_l1(names)
        if not resolved:
            return RestructureResult(record_id=rid, changed=False)
        # 两层: "当前项目" = 取数叶子按项目键分组。
        leaves = self._record_leaf_rows(rid)
        groups: Dict[str, List[SplitRow]] = {}
        for lf in leaves:
            groups.setdefault(self._kid_key(lf), []).append(lf)

        # 选 1 → 合并回无需拆分行(流程金额)。
        if len(resolved) == 1:
            cname, pid, key, pick = resolved[0]
            total = (
                ac._to_float(record.get("amount"))
                if record is not None
                else round(sum(c.split_amount for c in leaves), 2)
            )
            self.rebuild_record_structure(
                rid,
                [
                    {
                        "name": cname,
                        "pick": pick,
                        "codes": [(self._l1_shared_code(l1), total, "", [])],
                    }
                ],
            )
            return RestructureResult(record_id=rid, changed=True)

        # 选 ≥2 → 增/减对账。
        pick_keys = {r[2] for r in resolved}
        removed = set(groups) - pick_keys
        added = pick_keys - set(groups)
        if not removed and not added:
            return RestructureResult(record_id=rid, changed=False)
        total = round(sum(c.split_amount for c in leaves), 2)
        prior_calc = self._prior_basis_is_calc(leaves)
        branches = []
        if removed or not prior_calc:
            # 重新平均分: 每项目 total/N; 项目内按现有科目集等分, 标红。
            shares = self._equal_split(total, len(resolved))
            for idx, (cname, pid, key, pick) in enumerate(resolved):
                existing = groups.get(key)
                codes = (
                    [lf.cost_code for lf in existing]
                    if existing is not None
                    else [self._l1_shared_code(l1)]
                )
                codes = codes or [self._l1_shared_code(l1)]
                code_amts = self._equal_split(shares[idx], len(codes))
                branches.append(
                    {
                        "name": cname,
                        "pick": pick,
                        "codes": [
                            (codes[j], code_amts[j], ac.BASIS_AVERAGE, ["amount_assumed_average"])
                            for j in range(len(codes))
                        ],
                    }
                )
        else:
            # 仅新增且原全为分析计算: 保留原科目明细; 新增项目 → 1条共享码 0 元 + 标红待填。
            for cname, pid, key, pick in resolved:
                existing = groups.get(key)
                if existing is not None:
                    branches.append(
                        {"name": cname, "pick": pick, "codes": self._group_codes(existing)}
                    )
                else:
                    branches.append(
                        {
                            "name": cname,
                            "pick": pick,
                            "codes": [
                                (
                                    self._l1_shared_code(l1),
                                    0.0,
                                    ac.BASIS_CALC,
                                    ["amount_needs_user"],
                                )
                            ],
                        }
                    )
        self.rebuild_record_structure(rid, branches)
        return RestructureResult(record_id=rid, changed=True)

    @staticmethod
    def _normalize_codes(codes) -> List[str]:
        """规范化用户选择的成本码: 按 | 切、去空白、去重保序。"""
        if isinstance(codes, str):
            codes = [codes]
        out: List[str] = []
        for c in codes or ():
            for tok in str(c).split("|"):
                t = tok.strip()
                if t and t not in out:
                    out.append(t)
        return out

    def apply_cost_codes(self, row_id: str, codes, record=None) -> RestructureResult:
        """两层: 按用户在「流程Cost Code」列的选择重构拆分(成本科目维度)。
        - 拆分科目行(L3): 单选改本行成本码; 多选 → 本叶子所属项目按新科目集平均分成多条
          拆分科目行(标红), 其它项目不变。
        - 无需拆分行(L0): 单选 → 原地改码; 多选 → 展开为 流程行 + N 条拆分科目行
          (同项目, 流程金额平均分 + 标红)。
        - (遗留)拆分项目行(L2): 沿用旧路径处理本项目科目集。
        """
        row = self.all_rows.get(row_id)
        if row is None:
            return RestructureResult(record_id=-1)
        rid = row.record_id
        code_list = self._normalize_codes(codes)
        if row.level == 3:
            if len(code_list) <= 1:
                if code_list:
                    self.on_cell_changed(row_id, "cost_code", row.cost_code, code_list[0])
                return RestructureResult(record_id=rid, changed=bool(code_list))
            # 多选 → 把本叶子所属项目按新科目集平均分成多条叶子, 其它项目不变(两层)。
            leaves = self._record_leaf_rows(rid)
            target_key = self._kid_key(row)
            groups: Dict[str, List[SplitRow]] = {}
            order: List[str] = []
            for lf in leaves:
                k = self._kid_key(lf)
                if k not in groups:
                    groups[k] = []
                    order.append(k)
                groups[k].append(lf)
            branches = []
            for k in order:
                gleaves = groups[k]
                name = gleaves[0].project_name
                pick = gleaves[0].recognized_project_id or name
                if k == target_key:
                    proj_total = round(sum(lf.split_amount for lf in gleaves), 2)
                    cas = self._equal_split(proj_total, len(code_list))
                    branch_codes = [
                        (code_list[j], cas[j], ac.BASIS_AVERAGE, ["amount_assumed_average"])
                        for j in range(len(code_list))
                    ]
                else:
                    branch_codes = self._group_codes(gleaves)
                branches.append({"name": name, "pick": pick, "codes": branch_codes})
            self.rebuild_record_structure(rid, branches)
            return RestructureResult(record_id=rid, changed=True)
        if row.level == 0:
            if len(code_list) <= 1:
                self.on_cell_changed(
                    row_id, "cost_code", row.cost_code, code_list[0] if code_list else ""
                )
                return RestructureResult(record_id=rid, changed=True)
            total = (
                ac._to_float(record.get("amount"))
                if record is not None
                else float(row.split_amount or 0.0)
            )
            pick = row.recognized_project_id or row.project_name
            amts = self._equal_split(total, len(code_list))
            branches = [
                {
                    "name": row.project_name,
                    "pick": pick,
                    "codes": [
                        (code_list[j], amts[j], ac.BASIS_AVERAGE, ["amount_assumed_average"])
                        for j in range(len(code_list))
                    ],
                }
            ]
            self.rebuild_record_structure(rid, branches)
            return RestructureResult(record_id=rid, changed=True)
        if row.level == 2:
            l2s = [r for r in self.rows_by_record.get(rid, []) if r.level == 2]
            branches = []
            for l2 in l2s:
                pick = l2.recognized_project_id or l2.project_name
                if l2.row_id == row_id:
                    if not code_list:
                        branches.append(
                            {
                                "name": l2.project_name,
                                "pick": pick,
                                "codes": [],
                                "amount": float(l2.split_amount or 0.0),
                            }
                        )
                    else:
                        cas = self._equal_split(float(l2.split_amount or 0.0), len(code_list))
                        branches.append(
                            {
                                "name": l2.project_name,
                                "pick": pick,
                                "codes": [
                                    (
                                        code_list[j],
                                        cas[j],
                                        ac.BASIS_AVERAGE,
                                        ["amount_assumed_average"],
                                    )
                                    for j in range(len(code_list))
                                ],
                            }
                        )
                else:
                    branches.append(
                        {"name": l2.project_name, "pick": pick, "codes": self._branch_codes(l2)}
                    )
            self.rebuild_record_structure(rid, branches)
            return RestructureResult(record_id=rid, changed=True)
        return RestructureResult(record_id=rid, changed=False)

    def apply_receipt_split(
        self,
        record_id: int,
        code_amounts,
        *,
        record=None,
    ) -> "ReceiptSplitResult":
        """req1: 把 AI 读零售小票得到的「各工种 Cost Code → 金额」一键落成多条拆分科目行。

        ``code_amounts``: ``[(code, amount), ...]``(来自 ``TradeSplit.allocated_by_code``,
        税费已按比例摊入各码 —— owner 选定口径)。本方法把它落成本流程下的 N 条拆分科目行。

        ★owner 铁律: 各拆分求和必 = 总金额。引擎里"总金额"=本流程金额(split 必须聚合回流程额),
        所以以**本流程金额为锚**: 各码求和与流程额的差(销售税未摊净/非材料/认不出/OCR 与录入差)
        进**一条"待核对"余额行**(空码标黄, 交人工), 保证 Σ拆分 = 流程额恒成立。

        本行跨多个项目时**不动**(返回 ok=False, 交人工手动拆), 单项目才一键拆(零售小票常单项目)。
        """
        rid = int(record_id)
        pairs = [(str(c or "").strip(), round(float(a or 0.0), 2)) for c, a in (code_amounts or [])]
        pairs = [(c, a) for c, a in pairs if c]  # 丢掉空码(余额行下面单独补)
        if not pairs:
            return ReceiptSplitResult(rid, ok=False, reason="没有可用于拆分的 Cost Code")
        leaves = self._record_leaf_rows(rid)
        proj_keys = list(dict.fromkeys(self._kid_key(lf) for lf in leaves if lf.project_name))
        if len(proj_keys) > 1:
            return ReceiptSplitResult(
                rid, ok=False, reason="本行涉及多个项目，未做一键小票拆分（请手动拆分）"
            )
        # 项目名 + 识别串(pick): 取现有叶子, 缺则退回 record 的项目字段。
        if leaves:
            base = leaves[0]
            name = base.project_name or ""
            pick = base.recognized_project_id or base.project_name or ""
        elif record is not None:
            name = str(record.get("sw_project_addr") or record.get("desc_project_addr") or "")
            pick = name
        else:
            name = pick = ""
        # 锚 = 本流程金额(优先 record.amount, 否则现有叶子合计)。
        if record is not None:
            anchor = round(ac._to_float(record.get("amount")), 2)
        else:
            anchor = round(sum(lf.split_amount for lf in leaves), 2)
        assigned = round(sum(a for _c, a in pairs), 2)
        if anchor <= 0:  # 不知道总额(无 record 无叶子) → 退回各码合计, 不造负数余额行
            anchor = assigned
        codes = [(c, a, ac.BASIS_RECEIPT, []) for c, a in pairs]
        remainder = round(anchor - assigned, 2)
        if abs(remainder) >= 0.01:
            # 空码 → rebuild 里 _mark_unknown_cost_codes 自动标黄, 交人工核对/填码。
            codes.append(("", remainder, "小票拆分·余额(待核)", ["amount_needs_user"]))
        self.rebuild_record_structure(rid, [{"name": name, "pick": pick, "codes": codes}])
        return ReceiptSplitResult(
            rid,
            ok=True,
            leaf_count=len(codes),
            total=anchor,
            remainder=remainder if abs(remainder) >= 0.01 else 0.0,
        )

    def reset_record_to_auto(self, record) -> List[SplitRow]:
        """返回初始(item #4 S3)：把一条流程的拆分恢复为系统自动拆分，丢弃人工拆分/识别。
        auto_split 内部 _install 会覆盖该 record 的现有行(含用户行)。"""
        return self.auto_split(record)

    def rerecognize_unmatched(self) -> List[int]:
        """Refresh automatic leaf project identities, including existing master IDs."""
        from .project_map import recognize_split_project

        resolver = self._source_project_resolver or self._ensure_project_resolver()
        changed: List[int] = []
        for record_id, rows in self.rows_by_record.items():
            touched = False
            for row in rows:
                if row.level not in (0, 3):
                    continue
                overrides = getattr(row, "leaf_overrides_json", {}) or {}
                if (row.recognized_project_state in {"user", "manual_override", "ignored"}
                        or {"recognized_project_id", "recognized_project_name"}.intersection(overrides)):
                    continue
                rec = recognize_split_project(resolver, row.project_name)
                if (not rec.project_id and not rec.project_name and rec.state != "ignored"
                        and row.project_name.isdigit() and row.recognized_project_name == row.project_name):
                    rec.project_name = row.project_name
                existing = resolver.index.by_id.get((row.recognized_project_id or "").upper())
                if (existing and not rec.project_id and rec.state == "unmatched"
                        and row.recognized_project_state == "confirmed" and existing.name != row.project_name
                        and row.recognized_project_name in {row.project_name, existing.name}):
                    # A renamed directory entry retains its previously confirmed identity.
                    owner = resolver.resolve_token(existing.name)
                    if owner.project_id:
                        rec.project_id, rec.project_name, rec.state = owner.project_id, owner.project_name, owner.state
                current = (row.recognized_project_id, row.recognized_project_state, row.recognized_project_name)
                refreshed = (rec.project_id, rec.state, rec.project_name)
                if current == refreshed:
                    continue
                row.recognized_project_id, row.recognized_project_state, row.recognized_project_name = refreshed
                touched = True
            if touched:
                changed.append(record_id)
        return changed

    # ---- public API --------------------------------------------------------
    def _source_contract_split(self, record, source):
        from hashlib import sha256

        from .services.source_flow_details import SourceFlowResult
        if not isinstance(source, SourceFlowResult):
            raise ValueError("source_flow_result_type_invalid")
        from dataclasses import asdict, replace

        from .services.contract_index import ContractIndex
        from .services.contract_manual_migration import manual_allocation_protection

        contract_index = self.contract_index or ContractIndex([])
        project_index = self._source_project_index or self.project_index
        if getattr(self, "_bound_original_scopes", None):
            # A caller may supply details parsed before the ledger was bound.
            # Bind only unresolved raw sites; keep every actual master identity.
            from .project_addresses import site_mentions

            def bind_detail(detail):
                if detail.project_id.startswith("raw:"):
                    sites = site_mentions(detail.project_id[4:], project_field=True)
                    if len(sites) == 1:
                        return replace(detail, project_id="raw:" + project_index.original_caption(sites[0]))
                return detail

            source = replace(source, details=tuple(bind_detail(detail) for detail in source.details))
        derived = record.derived or {}
        if derived.get("recognized_vendor_state") == "user" or derived.get("vendor_is_manual") is True:
            # Explicit manual blank is authority, not absence. Only supplier
            # identity changes here; observed payee, source amounts and raw
            # approval proof remain untouched.
            supplier = str(derived.get("recognized_vendor_id") or "")
            source = replace(source, details=tuple(replace(detail, supplier_key=supplier,
                                                          source_supplier_name="", item_supplier=False)
                                                  for detail in source.details))
        existing = self.rows_by_record.get(record.record_id, [])
        locks = (record.derived or {}).get("contract_manual_locks", {})
        if not isinstance(locks, dict):
            raise ValueError("contract_manual_locks_invalid")
        by_id = {row.row_id: row for row in existing}
        protected = set()
        guards = {}
        for row in existing:
            values = asdict(row)
            values["leaf_overrides_json"] = getattr(row, "leaf_overrides_json", {})
            guard = manual_allocation_protection(values)
            guards[row.row_id] = guard
            if guard.protected_fields or guard.amount_locked or guard.legacy_amount_unknown:
                protected.add(row.row_id)
        mapped = [rid for ids in locks.values() for rid in ids]
        if (len(mapped) != len(set(mapped)) or any(rid not in by_id for rid in mapped)
                or any(item not in {d.source_item_id for d in source.details} for item in locks)):
            raise ValueError("contract_manual_source_mapping_invalid")
        if protected - set(mapped):
            # No source-item identity means no authority to refresh the
            # preserved tree's amount, project or cost-code cells.
            for row in existing:
                if "manual_source_item_mapping_required" not in row.warning_flags:
                    row.warning_flags.append("manual_source_item_mapping_required")
            return existing
        observed_total_minor = source.total_minor
        manual_source_amount_applied = False
        if derived.get("source_amount_is_manual") is True:
            from .services.contract_source_allocation import money_minor
            try:
                manual_total = money_minor(derived.get("source_amount_manual_value"))
            except ValueError:
                source = replace(source, total_minor=None,
                    reasons=tuple(dict.fromkeys((*source.reasons, "manual_source_amount_invalid"))))
            else:
                if source.ready and len(source.details) == 1:
                    # A single real source item has an unambiguous edited total.
                    # Change only the effective copy, never the approval evidence.
                    source = replace(source, total_minor=manual_total,
                        details=(replace(source.details[0], amount_minor=manual_total),))
                    manual_source_amount_applied = True
                    record.derived["source_amount_diagnostic"] = {
                        "amount_origin": "manual_source_amount",
                        "observed_total_minor": observed_total_minor,
                        "effective_total_minor": manual_total,
                        "delta_minor": manual_total - observed_total_minor}
                elif source.ready:
                    source = replace(source, total_minor=manual_total,
                        reasons=("manual_source_amount_allocation_required",))
                else:
                    source = replace(source, total_minor=manual_total)
        if not source.ready:
            record.derived["contract_manual_delta_minor"] = (
                source.total_minor - observed_total_minor
                if source.total_minor is not None and observed_total_minor is not None else None)
            row = SplitRow(f"{record.record_id}-L1", record.record_id, None, 0, 0,
                split_amount=(source.total_minor / 100 if source.total_minor is not None else 0),
                split_basis="source_flow_pending", warning_flags=list(source.reasons))
            if set(source.reasons) == {"detail_total_mismatch"}:
                # The amount remains pending. Assign the whole-record project only
                # when every observed detail independently identifies the same site.
                projects = {detail.project_id for detail in source.details}
                if len(projects) == 1 and (key := projects.pop()):
                    project = project_index.by_id.get(key.upper())
                    if project or key.startswith("raw:"):
                        row.recognized_project_id = project.project_id if project else ""
                        row.recognized_project_state = "confirmed" if project else "unmatched"
                        row.project_name = row.recognized_project_name = project.name if project else key[4:]
            self._install(record.record_id, [row])
            return [row]
        if sum(item.amount_minor for item in source.details) != source.total_minor:
            raise ValueError("source_flow_total_mismatch")
        from .services.contract_source_allocation import allocate_original_flow
        unlocked = tuple(detail for detail in source.details if detail.source_item_id not in locks)
        covered = {}
        for rid in mapped:
            row = by_id[rid]
            allocation = row.contract_allocation or {}
            if allocation.get("contract_id") and allocation.get("code") and allocation.get("project_id"):
                key = (allocation["project_id"], allocation["contract_id"], allocation["code"])
                covered[key] = covered.get(key, 0) + round(row.split_amount * 100)
        if "scope_allocations" in derived and not locks:
            effective = derived["effective_scope_details"]
            source = replace(source, details=effective, total_minor=sum(item.amount_minor for item in effective))
            allocations = derived["scope_allocations"]
            if sum(row.amount_minor for row in allocations) != source.total_minor:
                raise ValueError("scope_allocation_amount_mismatch")
        else:
            allocations = (allocate_original_flow(sum(d.amount_minor for d in unlocked), unlocked,
                           contract_index.source_eligibilities, covered=covered) if unlocked else ())
        from .services.contract_source_allocation import SOURCE_CONTRACT_REVIEW_BASES

        rows = []
        root_id = f"{record.record_id}-L1"
        leaf_count = len(allocations) + len(mapped)
        if leaf_count > 1:
            rows.append(SplitRow(root_id, record.record_id, None, 1, 0,
                                 split_amount=source.total_minor / 100))
        for index, allocation in enumerate(allocations):
            source_item = next(item for item in source.details
                               if item.source_item_id == allocation.source_item_id)
            expense = source_item.code if source_item.selected_code else allocation.code
            caption = source_item.original_code_description
            identity = repr((allocation.source_item_id, allocation.project_id,
                             allocation.code, allocation.contract_id))
            row_id = (root_id if leaf_count == 1 else
                      f"{record.record_id}-SRC-" + sha256(identity.encode()).hexdigest()[:20])
            project = project_index.by_id.get(allocation.project_id.upper())
            project_name = project.name if project else allocation.project_id.removeprefix("raw:")
            row = SplitRow(row_id, record.record_id,
                root_id if leaf_count > 1 else None,
                3 if leaf_count > 1 else 0, index + 1,
                project_name=project_name, cost_code=expense,
                split_amount=allocation.amount_minor / 100, split_basis=allocation.basis,
                recognized_project_id="" if allocation.project_id.startswith("raw:") else allocation.project_id,
                recognized_project_name=project_name,
                recognized_project_state="confirmed" if allocation.project_id and not allocation.project_id.startswith("raw:") else "unmatched",
                recognized_cost_code=expense, recognized_cost_code_desc=caption,
                recognized_cost_code_state="original" if caption else "confirmed" if expense else "unmatched",
                warning_flags=(["assumed_average"] if allocation.assumed_average else [])
                    + ([] if allocation.project_id else ["no_project_name"])
                    + ([allocation.basis] if allocation.basis in SOURCE_CONTRACT_REVIEW_BASES else []))
            row.contract_allocation = asdict(allocation)
            row.contract_allocation["source_work"] = {
                "source_item_id": source_item.source_item_id,
                "description": source_item.work_description,
            }
            if source_item.selected_code:
                row.contract_allocation["source_work"]["expense_code"] = expense
                if caption:
                    row.contract_allocation["source_work"]["original_code_description"] = caption
            if source_item.original_price_minor is not None:
                row.contract_allocation["source_work"].update(
                    original_price_minor=source_item.original_price_minor, price_basis=source_item.price_basis)
                row.warning_flags.append(source_item.price_basis)
            if source_item.item_supplier:
                row.contract_allocation["source_work"]["item_supplier"] = True
            if source_item.invoice_components:
                row.contract_allocation["source_work"]["invoice_components"] = source_item.invoice_components
            if source_item.invoice_relation_state:
                row.contract_allocation["source_work"]["invoice_relation_state"] = source_item.invoice_relation_state
            row.contract_allocation["amount_origin"] = (
                "manual_source_amount" if manual_source_amount_applied else "original_source")
            if manual_source_amount_applied:
                row.contract_allocation["observed_source_total_minor"] = observed_total_minor
                row.contract_allocation["effective_source_total_minor"] = source.total_minor
                row.contract_allocation["manual_source_delta_minor"] = source.total_minor - observed_total_minor
            if source_item.project_evidence:
                field_name, extracted = source_item.project_evidence
                row.contract_allocation["project_evidence"] = {"field": field_name, "extracted": extracted}
                match = project_index.resolve_one(extracted)
                if (match.is_matched and match.raw_match and match.raw_match.parent_id
                        and match.matched.project_id == allocation.project_id
                        and match.raw_match.project_id != allocation.project_id
                        and match.method in {"site_part", "exact_name", "number_and_name"}):
                    physical = match.raw_match
                    row.contract_allocation["project_evidence"].update(
                        site_project_id=physical.project_id, site_project_name=physical.name)
            row.contract_allocation["supplier_key"] = source_item.supplier_key
            rows.append(row)
        for rid in mapped:
            original = by_id[rid]
            if leaf_count > 1 and rid == root_id:
                # An old unsplit locked row cannot also become its own parent.
                return existing
            rows.append(replace(original, parent_row_id=root_id if leaf_count > 1 else None,
                                level=3 if leaf_count > 1 else 0))
        leaves_total = sum(round(row.split_amount * 100) for row in rows if row.level in (0, 3))
        record.derived["contract_manual_delta_minor"] = leaves_total - observed_total_minor
        if leaf_count > 1:
            rows[0].split_amount = leaves_total / 100
        self._install(record.record_id, rows)
        return rows

    def original_flow(self, record):
        source = (getattr(record, "derived", None) or {}).get("source_flow_result")
        from .integrations.original_form_input_status import has_original_form_input

        raw_source = dict(record.derived.get("original_source") or record.raw)
        if "raw_json" not in raw_source:
            raw_source["raw_json"] = dict(record.raw)
        if source is None and (getattr(self.contract_index, "source_mode", False)
                               or has_original_form_input(raw_source)):
            from .integrations.source_flow_evidence import source_form_flow_result
            from .services.supplier_directory import supplier_resolver_from_index

            vendor_resolver = getattr(self.contract_index, "vendor_resolver", None)
            if vendor_resolver is None:
                vendor_resolver = supplier_resolver_from_index(None)
            from .integrations.original_form_input_status import bind_original_form_input
            observed_legacy = (
                raw_source.get("source_key") in {"speed_lark", "payment_lark"}
                and not has_original_form_input(raw_source)
                and bind_original_form_input(raw_source).reasons == ("original_form_evidence_missing",)
            )
            if not observed_legacy:
                # Present/restrictive original-form inputs retain strict binding.
                source = source_form_flow_result(raw_source,
                    project_resolver=self._source_project_resolver or self._ensure_project_resolver(),
                    vendor_resolver=vendor_resolver,
                    code_index=self.cost_code_index)
            else:
                # Source-backed contracts do not invalidate persisted observed
                # project/amount positions on an existing source transaction.
                # Never use prior generated split rows as source evidence.
                from .services.source_flow_details import adapt_source_transaction

                source = adapt_source_transaction(raw_source,
                    project_resolver=self._source_project_resolver or self._ensure_project_resolver(),
                    vendor_resolver=vendor_resolver,
                    code_index=self.cost_code_index,
                    contract_supplier="" if raw_source.get("source_key") == "payment_lark" else None)
            record.derived["source_flow_result"] = source
        return source

    def auto_split(self, record: Record) -> list[SplitRow]:
        """Build the initial tree for ``record`` (item 1, bullets ①–③).

        Fix 5: collapse duplicate tokens before deciding to split. A cell with
        ``"CC001 | CC001"`` represents a single cost code; we must not create
        spurious 二级行 for it.

        Phase 1.3 refinements:
          * Use ``flow_split_amount`` (not ``sw_split_amount``) as the "按流程拆分"
            source per item 1.⑭ point 3 — that column holds the original
            workbook-provided per-project amounts.
          * Item 16 fix: if both ``amount`` and ``flow_split_amount`` are
            empty AND there is at most one project + one cost code, emit a
            single empty row with ``cost_code=""``, ``split_amount=0`` and
            no basis label so the grid does not invent defaults.
        """
        source = self.original_flow(record)
        if source is not None:
            from .integrations.source_flow_evidence import source_currency_blocking_reason
            reason = source_currency_blocking_reason(record.derived.get("original_source") or source.raw_source or record.raw)
            rows = self._source_contract_split(record, source)
            for row in rows:
                row.warning_flags = [flag for flag in row.warning_flags if flag != "source_currency_unsupported_or_ambiguous"]
                if reason:
                    row.warning_flags.append("source_currency_unsupported_or_ambiguous")
            record.derived["source_currency_blocking_reason"] = reason
            return rows
        from .project_map import project_label_positions
        from .services.source_flow_details import _item_project_evidence

        resolver = self._ensure_project_resolver()
        labels = project_label_positions(record.get("sw_project_addr"), resolver)
        columns = {key: str(record.get(key) or "").split("|") for key in
                   ("desc_project_addr", "desc_project", "desc_details", "desc_reason", "remark")}
        money_slots = str(record.get("flow_split_amount") or "").split("|")
        slots = max(len(labels), len(money_slots))
        proj_raw = []
        declared_doors = set()
        for pos in range(slots):
            explicit = labels[pos] if len(labels) == slots else labels[0] if len(labels) == 1 else ""
            related = {key: values[pos] for key, values in columns.items() if len(values) == slots}
            entry = {"project": explicit, "project_evidence": related,
                     "amount": money_slots[pos] if len(money_slots) == slots else record.get("amount")}
            source = record.raw
            if record.get("source_key") == "ramp":
                source = record.derived.get("original_source") or source
            matches = _item_project_evidence(entry, source, resolver, single_item=slots == 1)
            if len(labels) == len(money_slots) > 1:
                # A standard project explicitly paired with this amount owns
                # the item even when copied description columns are stale.
                declared = resolver.field_projects(explicit, project_field=True)
                if (len(declared) == 1 and declared[0].project_id
                        and str(explicit).strip().casefold() in resolver.index.by_name_lower):
                    matches = [("project", declared[0])]
            names = [result.project_name or result.original_name for _, result in matches]
            declared_doors.update(name for name in names if name and name.isdigit())
            if names:
                proj_raw.extend(names)
            elif str(explicit or "").strip().isdigit() and resolver.resolve_token(explicit).candidates:
                # Preserve ambiguous door evidence for directory changes without selecting an owner.
                proj_raw.append(str(explicit).strip())
            elif slots > 1:
                proj_raw.append("")
        code_raw = source_cost_code_items(record.get("sw_cost_code"))
        projects = list(dict.fromkeys(proj_raw))
        codes = list(dict.fromkeys(code_raw))
        # 卡顿·修#17(2026-06-24): amount 原读两次(_to_float + amount_blank), record.get 是纯字典取值
        # (schema.py:269, 无副作用, 中间无人改 record)。读一次存局部复用 = 纯重构, 逐字节等价, 不需 flag。
        amount_raw = record.get("amount")
        total = ac._to_float(amount_raw)
        flow_split_amt = record.get("flow_split_amount", "")
        amt_raw = split_multi_token(flow_split_amt)
        detail_projects = split_multi_token(record.get("desc_details"))
        parsed_amts = [ac._to_float(a) for a in amt_raw]
        amount_blank = not (amount_raw or "").strip()

        # 流程拆分金额给出每个分项金额时 → 一项一行、保留重复成本码 (决策Q1)。
        has_entry_amounts = len(amt_raw) >= 2
        if has_entry_amounts:
            # An explicit empty slot still belongs to its amount entry. The
            # generic multi-value parser drops empty slots and shifts identity.
            positional_codes = source_cost_code_items(
                record.get("sw_cost_code"), preserve_empty=True
            )
            if len(positional_codes) == len(amt_raw):
                code_raw = [value.strip() for value in positional_codes]
        multi_project = len(projects) > 1
        multi_code = len(codes) > 1 or has_entry_amounts

        # If neither dimension needs splitting, this row is a single row.
        if not multi_project and not multi_code:
            # Item 16 fix — neither Amount nor flow_split_amount populated:
            # leave the row blank so the user notices the missing data
            # instead of seeing a misleading 0.00 / default basis.
            if amount_blank and not (flow_split_amt or "").strip():
                row = SplitRow(
                    row_id=f"{record.record_id}-L1",
                    record_id=record.record_id,
                    parent_row_id=None,
                    level=0,
                    sort_order=0,
                    project_name=projects[0] if projects else "",
                    cost_code="",
                    split_amount=0.0,
                    split_basis="",
                    is_synthetic=True,
                    split_dim="none",
                )
            else:
                row = SplitRow(
                    row_id=f"{record.record_id}-L1",
                    record_id=record.record_id,
                    parent_row_id=None,
                    level=0,
                    sort_order=0,
                    project_name=projects[0] if projects else "",
                    cost_code=codes[0] if codes else "",
                    split_amount=total,
                    split_basis="",
                    is_synthetic=True,
                    split_dim="none",
                )
                self._mark_unknown_cost_codes(row)
            self._recognize_row(row, declared_doors=declared_doors)
            self._recognize_cost_code_row(row, record)  # 动态成本大改造 M1: 识别Cost Code
            self._install(record.record_id, [row])
            return [row]

        # Build the L1 row that holds the aggregated values.
        l1 = SplitRow(
            row_id=f"{record.record_id}-L1",
            record_id=record.record_id,
            parent_row_id=None,
            level=1,
            sort_order=0,
            project_name=" | ".join(projects),
            cost_code=" | ".join(codes),
            split_amount=total,
            split_basis="",
        )
        children: List[SplitRow] = [l1]

        def _amounts_for(tokens):
            """Allocate amounts to ``tokens``. When 流程拆分金额 supplies exactly one
            value per row, honour it by position (决策Q1/Q2: 按位置/按流程详情顺序,
            包含 0 元分项); otherwise fall back to the heuristic classifier."""
            n = len(tokens)
            if n >= 1 and len(amt_raw) == n:
                return [(parsed_amts[i], ac.BASIS_FLOW, "") for i in range(n)]
            res = ac.classify_and_split(
                record.get("desc_reason"),
                record.get("desc_details"),
                flow_split_amt,
                tokens,
                total,
                record.get("desc_project"),
            )
            return [
                (
                    res[i].amount if i < len(res) else 0.0,
                    res[i].basis if i < len(res) else ac.BASIS_AVERAGE,
                    getattr(res[i], "note", "") if i < len(res) else "",
                )
                for i in range(n)
            ]

        def _add_leaf(project_name, code, amt, basis, note="", extra_flags=()):
            """两层模型: 拆分科目行(level 3) = 取数叶子, 自带 项目+科目+金额+项目识别,
            直接挂在流程行(L1)下。不再有中间的拆分项目行(L2)。"""
            flags = list(extra_flags)
            if note == "sum_mismatch":
                flags.append("split_amount_total_mismatch")
            if basis == ac.BASIS_AVERAGE:
                flags.append("amount_assumed_average")
            leaf = SplitRow(
                row_id=f"{record.record_id}-L3-{len(children) - 1}",
                record_id=record.record_id,
                parent_row_id=l1.row_id,
                level=3,
                sort_order=len(children),
                project_name=project_name,
                cost_code=code,
                split_amount=amt,
                split_basis=basis,
                warning_flags=flags,
            )
            self._mark_unknown_cost_codes(leaf)
            self._recognize_row(leaf, declared_doors=declared_doors)
            self._recognize_cost_code_row(leaf, record)  # 动态成本大改造 M1: 识别Cost Code
            children.append(leaf)
            return leaf

        if multi_project:
            # 流程项目名称 的顺序对多项目行不可靠；流程详情(desc_details) 给出
            # 成本码/金额对应的正确项目顺序 (决策Q2/Q3)。能对上数量就用它，否则退回
            # 原顺序并标记 project_order_unconfirmed 让用户确认 (决策2)。
            order_source_ok = len(detail_projects) >= 2 and (
                len(detail_projects) == len(code_raw)
                or (len(code_raw) <= 1 and len(detail_projects) == len(proj_raw))
            )
            display_projects = list(proj_raw)
            if order_source_ok:
                mapped = []
                for detail in detail_projects:
                    label = project_name_from_detail(detail, proj_raw)
                    if label not in proj_raw:
                        matches = resolver.field_projects(detail, project_field=False)
                        label = (matches[0].project_name or matches[0].original_name) if len(matches) == 1 else ""
                    mapped.append(label)
                if all(label and label in proj_raw for label in mapped):
                    display_projects = mapped
                else:
                    order_source_ok = False
            row_projects = display_projects

            if len(codes) <= 1 and not (
                has_entry_amounts and len(code_raw) == len(row_projects)
                and any(not code for code in code_raw)
            ):
                # Case A: 多项目共享"单一(去重后)成本码" → 每项目1条拆分项目行, 各挂1条拆分
                # 科目行(共享码)。注意: 看的是"去重后的科目数"(codes), 不是原始条目数(code_raw)
                # ——源里把同一个码按金额段重复列(如 "08-10|08-10")仍是单科目, 不是 mismatch。
                l1.split_dim = "project"
                shared_code = codes[0] if codes else ""
                amts = _amounts_for(display_projects)
                for i, p in enumerate(display_projects):
                    amt, basis, note = amts[i]
                    _add_leaf(p, shared_code, amt, basis, note)
            elif len(code_raw) == len(row_projects):
                # Case B: 项目↔成本码 一一配对 → 每项目1条拆分项目行, 各挂1条拆分科目行。
                l1.split_dim = "both"
                amts = _amounts_for(display_projects)
                extra = () if order_source_ok else ("project_order_unconfirmed",)
                for i, p in enumerate(display_projects):
                    amt, basis, note = amts[i]
                    _add_leaf(p, code_raw[i], amt, basis, note, extra_flags=extra)
            else:
                # Case C / mismatch (决策: 方案甲): 数量对不上、说不清科目归属 → 只拆到
                # 拆分项目行(L2 叶子), 成本码合并写行上 + 整条标红, 等用户手动给每项目选科目。
                l1.split_dim = "both"
                merged_code = " | ".join(codes)
                amts = _amounts_for(projects)
                for i, p in enumerate(projects):
                    amt, basis, note = amts[i]
                    _add_leaf(
                        p,
                        merged_code,
                        amt,
                        basis,
                        note,
                        extra_flags=("cost_code_count_mismatch",),
                    )
        else:
            # Case D: 单项目、多成本码 → 1条拆分项目行, 每科目1条拆分科目行。有每项金额则
            # 保留全部条目(含重复)，否则去重 (Fix 5)。
            l1.split_dim = "cost_code"
            effective_codes = code_raw if has_entry_amounts else codes
            if has_entry_amounts and len(code_raw) <= 1:
                effective_codes = [(code_raw[0] if code_raw else "")] * len(amt_raw)
            shared_proj = proj_raw[0] if proj_raw else (projects[0] if projects else "")
            amts = _amounts_for(effective_codes)
            for i, c in enumerate(effective_codes):
                amt, basis, note = amts[i]
                _add_leaf(shared_proj, c, amt, basis, note)

        # 聚合(两层): 流程行 = Σ其直接拆分科目行(叶子)。
        leaves = [c for c in children if c.level == 3]
        l1.split_amount = round(sum(c.split_amount for c in leaves), 2)
        l1.split_basis = next((c.split_basis for c in leaves), "")
        l1.project_name = " | ".join(
            dict.fromkeys(c.project_name for c in leaves if c.project_name)
        )
        l1.cost_code = " | ".join(dict.fromkeys(c.cost_code for c in leaves if c.cost_code))
        self._install(record.record_id, children)
        return children

    def subtree_row_ids(self, row_id: str) -> set:
        """Return ``row_id`` plus every descendant split-row id (二级/三级).

        Used by 「打开上级完整行」 so the parent 一级行 can be shown together with
        its child split rows (项目⑤).
        """
        root = self.all_rows.get(row_id)
        if root is None:
            return set()
        record_rows = self.rows_by_record.get(root.record_id, [])
        subtree = {row_id}
        changed = True
        while changed:
            changed = False
            for r in record_rows:
                if r.parent_row_id in subtree and r.row_id not in subtree:
                    subtree.add(r.row_id)
                    changed = True
        return subtree

    # ---- mutations --------------------------------------------------------
    def insert_child(self, parent_row_id: str) -> Optional[SplitRow]:
        parent = self.all_rows.get(parent_row_id)
        if not parent or parent.level >= 3:
            return None
        siblings = [
            r
            for r in self.rows_by_record.get(parent.record_id, [])
            if r.parent_row_id == parent_row_id
        ]
        # 两层: 只在流程行(L1)下插拆分科目行(L3叶子)。无需拆分行(L0)先升为流程行。
        if parent.level == 0:
            parent.level = 1
            parent.is_synthetic = False
            parent.is_user_modified = True
            parent.split_dim = parent.split_dim or "manual"
        # v28 手动行上云: row_id 用 uuid 后缀(不用本机递增计数器), 保证跨机全局唯一——
        # 否则 A、B 两机各插第一条都得 "{rec}-L3-0", pull 时撞 split_rows 的 row_id 主键。
        # (_next_child_index/_row_suffix_int 的 max-scan 会跳过非整数后缀, hex 后缀无害。)
        row_id = f"{parent.record_id}-L3-{uuid.uuid4().hex[:8]}"
        level = 3
        new_row = SplitRow(
            row_id=row_id,
            record_id=parent.record_id,
            parent_row_id=parent_row_id,
            level=level,
            sort_order=self._next_sort_order(parent.record_id),
            project_name=parent.project_name,
            cost_code=parent.cost_code,
            split_amount=0.0,
            split_basis=ac.BASIS_MANUAL,
            is_user_modified=True,
        )
        self.rows_by_record.setdefault(parent.record_id, []).append(new_row)
        self.all_rows[new_row.row_id] = new_row
        self._recompute_aggregate(parent.record_id)
        return new_row

    def delete_row(self, row_id: str) -> List[str]:
        warnings: List[str] = []
        row = self.all_rows.get(row_id)
        if not row:
            return warnings
        rid = row.record_id
        rows = self.rows_by_record.get(rid, [])
        descendants = self._collect_descendants(rows, row_id)
        survivors = [r for r in rows if r.row_id != row_id and r.row_id not in descendants]
        self.rows_by_record[rid] = survivors
        self.all_rows.pop(row_id, None)
        for d in descendants:
            self.all_rows.pop(d, None)
        # 删除后把该记录的存活行标记为用户行，使整条记录"被用户编辑过"，从而在
        # 重导/版本升级重建时受保护(见 split_cache._DELETE_AUTO_ROWS_SQL)——否则
        # 纯删除的记录全是自动行，会被当作 missing 重算，删掉的行又被生成回来。
        for r in survivors:
            r.is_user_modified = True
        # 方案甲: 不再因"拆分行数量少于 2"告警(单项目/单科目合法)。
        return warnings

    # ---- 条23: 删除前快照子树 + 恢复(修改记录与恢复) -----------------------
    _SNAPSHOT_FIELDS = (
        "row_id",
        "record_id",
        "parent_row_id",
        "level",
        "sort_order",
        "project_name",
        "cost_code",
        "split_amount",
        "split_basis",
        "recognized_project_id",
        "recognized_project_state",
        "recognized_project_name",
        "recognized_cost_code",
        "recognized_cost_code_state",
        "recognized_cost_code_desc",
    )

    def snapshot_subtree(self, row_id: str) -> List[Dict]:
        """条23: 删除某拆分行**前**, 把该行 + 其全部后代快照成 dict 列表(供恢复)。

        拆分行是唯一**硬删**数据, 删了不存快照就找不回。返回 ``[]`` 表示找不到该行。
        """
        row = self.all_rows.get(row_id)
        if row is None:
            return []
        rows = self.rows_by_record.get(row.record_id, [])
        subtree = {row_id} | self._collect_descendants(rows, row_id)
        out: List[Dict] = []
        for r in rows:
            if r.row_id not in subtree:
                continue
            d = {f: getattr(r, f) for f in self._SNAPSHOT_FIELDS}
            d["warning_flags"] = list(r.warning_flags or [])
            out.append(d)
        return out

    def restore_rows(self, snapshot: Sequence[Dict]) -> List[int]:
        """条23: 把 ``snapshot_subtree`` 的行恢复进引擎, **强制 is_user_modified=True**(否则下次
        重拆 ``update_for_records`` 安全阀会把它当自动行再删掉), 与存活行合并后按 sort_order
        ``_install``。返回受影响的 record_id 列表(供持久化)。已存在同 row_id 的跳过(幂等)。"""
        if not snapshot:
            return []
        by_record: Dict[int, List[Dict]] = {}
        for d in snapshot:
            by_record.setdefault(int(d.get("record_id")), []).append(d)
        affected: List[int] = []
        for rid, dicts in by_record.items():
            existing = list(self.rows_by_record.get(rid, []))
            existing_ids = {r.row_id for r in existing}
            restored = [
                self._snapshot_to_row(d) for d in dicts if str(d.get("row_id")) not in existing_ids
            ]
            if not restored:
                continue
            merged = existing + restored
            merged.sort(key=lambda r: r.sort_order)
            self._install(rid, merged)
            affected.append(rid)
        return affected

    @staticmethod
    def _snapshot_to_row(d: Dict) -> "SplitRow":
        return SplitRow(
            row_id=str(d.get("row_id")),
            record_id=int(d.get("record_id")),
            parent_row_id=d.get("parent_row_id"),
            level=int(d.get("level") or 1),
            sort_order=int(d.get("sort_order") or 0),
            project_name=d.get("project_name") or "",
            cost_code=d.get("cost_code") or "",
            split_amount=float(d.get("split_amount") or 0.0),
            split_basis=d.get("split_basis") or "",
            warning_flags=list(d.get("warning_flags") or []),
            is_user_modified=True,  # 关键: 恢复行视为用户行, 防重拆再删
            recognized_project_id=d.get("recognized_project_id") or "",
            recognized_project_state=d.get("recognized_project_state") or "",
            recognized_project_name=d.get("recognized_project_name") or "",
            recognized_cost_code=d.get("recognized_cost_code") or "",
            recognized_cost_code_state=d.get("recognized_cost_code_state") or "",
            recognized_cost_code_desc=d.get("recognized_cost_code_desc") or "",
        )

    def on_cell_changed(
        self,
        row_id: str,
        column: str,
        old_value: str,
        new_value: str,
    ) -> List[Propagation]:
        """Apply mutation rules ③ ④ ⑤ ⑥ ⑦ ⑨ from item 1."""
        out: List[Propagation] = []
        row = self.all_rows.get(row_id)
        if not row:
            return out

        # 手工 split amount edit
        if column == "split_amount":
            # 方案甲: 小计行(有子行的流程行/拆分项目行)金额=子行之和, 不可直接改。
            if any(
                r.parent_row_id == row.row_id for r in self.rows_by_record.get(row.record_id, [])
            ):
                out.append(
                    Propagation(
                        op="warn",
                        message="该行是小计行(金额=其子行之和), 请改其子行金额。",
                        message_key="ui.edit.split.subtotal_read_only",
                    )
                )
                return out
            try:
                new_amount = float(str(new_value).replace(",", ""))
            except ValueError:
                return out
            # 修#12 (owner 2026-06-24): 原硬校验"拆分金额合计不能大于被拆分金额"会阻断用户在
            # "上级完整行"弹窗里逐格调整中间值 (例如把 A 行从 80 改成 50, 但 B 行还没改, 暂态求和
            # 可能 > 限额)。owner 决策: 改成**只警告不阻断**, 用户的输入按原样写入, 派生求和按真实值算,
            # 超额由视图层显红/提示 (不是 bug, 是 owner 自愿的中间状态)。
            # 数据/同步零影响 (写本地 + 入 sync_queue 路径完全不变)。
            # flag COSTFLOW_ENFORCE_SPLIT_AMOUNT_LIMIT=1 退回原硬阻断行为。
            limit = self._split_amount_limit(row)
            if limit is not None:
                rows = self.rows_by_record.get(row.record_id, [])
                siblings = [
                    r
                    for r in rows
                    if r.parent_row_id == row.parent_row_id and r.row_id != row.row_id
                ]
                sibling_total = sum(float(r.split_amount or 0.0) for r in siblings)
                if sibling_total + new_amount > limit + 0.01:
                    out.append(
                        Propagation(
                            op="warn",
                            message=(
                                f"提示: 拆分金额合计 {sibling_total + new_amount:,.2f} "
                                f"已超过被拆分金额 {limit:,.2f}, 请记得调整。"
                            ),
                            message_key="ui.edit.split.amount_over_limit",
                            message_params={
                                "total": f"{sibling_total + new_amount:,.2f}",
                                "limit": f"{limit:,.2f}",
                            },
                        )
                    )
                    # 默认不阻断, 让用户输入通过 (owner 2026-06-24)
                    if os.environ.get("COSTFLOW_ENFORCE_SPLIT_AMOUNT_LIMIT", "0") == "1":
                        return out  # 老硬阻断行为 (回退用)
            row.split_amount = new_amount
            row.split_basis = ac.BASIS_MANUAL
            row.is_user_modified = True
            self._recompute_aggregate(row.record_id)
            out.append(
                Propagation(op="update", row_id=row_id, column="split_basis", value=ac.BASIS_MANUAL)
            )
            return out

        if column == "project_name":
            row.project_name = str(new_value or "")
            row.is_user_modified = True
            # item 1C-2: 用户改了该行拆分项目名 → 只重算"该行"的识别(冻结其它)。
            self._recognize_row(row)
            # Bullet ④: editing L3 propagates to L2 (same project name).
            if row.level == 3 and row.parent_row_id:
                parent = self.all_rows.get(row.parent_row_id)
                if parent:
                    parent.project_name = row.project_name
                    out.append(
                        Propagation(
                            op="update",
                            row_id=parent.row_id,
                            column="project_name",
                            value=parent.project_name,
                        )
                    )
            # Bullet ⑤: L1 multi-project -> single -> auto-delete L2 children that
            # were created from project split.
            if row.level == 1:
                self._propagate_l1_collapse(row, out, dim="project")
            self._recompute_aggregate(row.record_id)
            return out

        if column == "cost_code":
            row.cost_code = str(new_value or "")
            row.warning_flags = [f for f in (row.warning_flags or []) if f != "unknown_cost_code"]
            self._mark_unknown_cost_codes(row)
            row.is_user_modified = True
            # Bullet ⑨ propagation upward.
            if row.level == 3 and row.parent_row_id:
                parent = self.all_rows.get(row.parent_row_id)
                if parent:
                    self._rebuild_parent_aggregate_str(parent, "cost_code")
                    out.append(
                        Propagation(
                            op="update",
                            row_id=parent.row_id,
                            column="cost_code",
                            value=parent.cost_code,
                        )
                    )
            if row.level == 1:
                self._propagate_l1_collapse(row, out, dim="cost_code")
            self._recompute_aggregate(row.record_id)
            return out

        if column == "remark":
            row.is_user_modified = True
            return out

        return out


    # ---- "hide split rows" helper (bullet ⑪) ------------------------------
    def rows_to_hide_when_split_hidden(self) -> List[str]:
        """工具栏「隐藏被拆分行」: 方案甲下隐藏所有"有子行的"行(流程行 + 有科目行的拆分
        项目行), 只留最末级叶子(拆分科目行 / 叶子拆分项目行 / 无需拆分行)。"""
        out: List[str] = []
        for rows in self.rows_by_record.values():
            parent_ids = {r.parent_row_id for r in rows if r.parent_row_id}
            for r in rows:
                if r.row_id in parent_ids:  # 有子行 = 非叶子(小计行)
                    out.append(r.row_id)
        return out

    # ---- internals --------------------------------------------------------
    def _install(self, record_id: int, rows: Sequence[SplitRow]) -> None:
        # Remove old rows for this record
        for r in self.rows_by_record.get(record_id, []):
            self.all_rows.pop(r.row_id, None)
        self.rows_by_record[record_id] = list(rows)
        for r in rows:
            self.all_rows[r.row_id] = r

    def _mark_unknown_cost_codes(self, row: SplitRow) -> None:
        codes = split_multi_token(row.cost_code)
        if not codes:
            return
        if any(self.cost_code_index.get(code) is None for code in codes):
            if "unknown_cost_code" not in row.warning_flags:
                row.warning_flags.append("unknown_cost_code")

    def _split_amount_limit(self, row: SplitRow) -> Optional[float]:
        if row.level <= 1:
            return None
        parent = self.all_rows.get(row.parent_row_id or "")
        if parent is None:
            return None
        if parent.level == 1:
            return float(parent.split_amount or 0.0)
        grand = self.all_rows.get(parent.parent_row_id or "")
        if grand is None:
            return float(parent.split_amount or 0.0)
        return float(parent.split_amount or 0.0)

    def _next_sort_order(self, record_id: int) -> int:
        rows = self.rows_by_record.get(record_id, [])
        return max((r.sort_order for r in rows), default=0) + 1

    def _collect_descendants(self, rows: Sequence[SplitRow], row_id: str) -> set:
        out = set()
        frontier = [row_id]
        while frontier:
            cur = frontier.pop()
            for r in rows:
                if r.parent_row_id == cur:
                    out.add(r.row_id)
                    frontier.append(r.row_id)
        return out

    def _next_child_index(
        self, record_id: int, level_tag: str, parent_idx: Optional[int] = None
    ) -> int:
        """Return the next numeric suffix without reusing deleted row ids."""
        prefix = f"{record_id}-{level_tag}-"
        if level_tag == "L3" and parent_idx is not None:
            prefix = f"{record_id}-L3-{parent_idx}-"
        max_idx = -1
        for row_id in self.all_rows:
            if not row_id.startswith(prefix):
                continue
            try:
                max_idx = max(max_idx, int(row_id.rsplit("-", 1)[-1]))
            except ValueError:
                continue
        return max_idx + 1

    @staticmethod
    def _row_suffix_int(row_id: str, *, default: int = 0) -> int:
        try:
            return int(str(row_id).rsplit("-", 1)[-1])
        except (TypeError, ValueError):
            return int(default or 0)

    def _recompute_aggregate(self, record_id: int) -> None:
        """两层聚合: 流程行(L1) = Σ其取数叶子(无子行的行)。无需拆分行(L0)不动。
        兼容遗留中间层(旧用户拆分项目行 L2 有子): 先把它卷成其子之和, 再由叶子汇总到 L1。"""
        rows = self.rows_by_record.get(record_id, [])
        l1 = next((r for r in rows if r.level == 1), None)
        if not l1:
            return
        parent_ids = {r.parent_row_id for r in rows if r.parent_row_id}
        # 遗留中间层先卷一次(两层模型 auto_split 不再产生 L2, 仅保护历史用户行)。
        for mid in rows:
            if mid.row_id in parent_ids and mid.level == 2:
                kids = [r for r in rows if r.parent_row_id == mid.row_id]
                mid.split_amount = round(sum(r.split_amount for r in kids), 2)
                mid.cost_code = " | ".join(dict.fromkeys(r.cost_code for r in kids if r.cost_code))
        leaves = [r for r in rows if r.row_id not in parent_ids]
        if leaves:
            l1.split_amount = round(sum(r.split_amount for r in leaves), 2)
            l1.project_name = " | ".join(
                dict.fromkeys(r.project_name for r in leaves if r.project_name)
            )
            l1.cost_code = " | ".join(dict.fromkeys(r.cost_code for r in leaves if r.cost_code))

    def _rebuild_parent_aggregate_str(self, parent: SplitRow, attr: str) -> None:
        rows = self.rows_by_record.get(parent.record_id, [])
        kids = [
            getattr(r, attr) for r in rows if r.parent_row_id == parent.row_id and getattr(r, attr)
        ]
        setattr(parent, attr, " | ".join(dict.fromkeys(kids)))

    def _propagate_l1_collapse(self, l1: SplitRow, out: List[Propagation], *, dim: str) -> None:
        """Bullets ⑤ ⑥: 流程行的多项目/多科目被改回单值 → 删掉其拆分科目行(叶子)。"""
        tokens = split_multi_token(l1.project_name if dim == "project" else l1.cost_code)
        if len(tokens) <= 1:
            rows = self.rows_by_record.get(l1.record_id, [])
            kids = [r for r in rows if r.parent_row_id == l1.row_id]
            if kids:
                for r in kids:
                    self.delete_row(r.row_id)
                msg = (
                    f"流程 {l1.record_id} 的多 {'项目' if dim == 'project' else 'Cost Code'} "
                    f"改为单 {'项目' if dim == 'project' else 'Cost Code'}，已自动删除拆分科目行。"
                )
                self.warn_callback(msg)
                out.append(
                    Propagation(
                        op="warn",
                        message=msg,
                        message_key=(
                            "ui.edit.split.project_collapse_removed"
                            if dim == "project"
                            else "ui.edit.split.cost_code_collapse_removed"
                        ),
                        message_params={"record_id": l1.record_id},
                    )
                )

    # ---- persistence helpers ----------------------------------------------
    def to_dict_rows(self, record_id: int) -> List[Dict]:
        out: List[Dict] = []
        for r in self.rows_by_record.get(record_id, []):
            out.append(
                {
                    "row_id": r.row_id,
                    "record_id": r.record_id,
                    "parent_row_id": r.parent_row_id,
                    "level": r.level,
                    "sort_order": r.sort_order,
                    "project_name": r.project_name,
                    "cost_code": r.cost_code,
                    "split_amount": r.split_amount,
                    "split_basis": r.split_basis,
                    "warning_flags": list(r.warning_flags),
                    "is_user_modified": r.is_user_modified,
                    "recognized_project_id": r.recognized_project_id,
                    "recognized_project_state": r.recognized_project_state,
                    "recognized_project_name": r.recognized_project_name,
                    "recognized_cost_code": r.recognized_cost_code,
                    "recognized_cost_code_state": r.recognized_cost_code_state,
                    "recognized_cost_code_desc": r.recognized_cost_code_desc,
                    "contract_allocation": dict(r.contract_allocation),
                }
            )
        return out

    def hydrate_from_db_rows(self, db_rows) -> None:
        """Restore previously persisted split rows."""

        def _opt(r, key):
            # sqlite Row lacks .get and raises for missing columns; tolerate rows
            # persisted before the recognition columns existed.
            try:
                return r[key]
            except (KeyError, IndexError):
                return ""

        groups: Dict[int, List[SplitRow]] = {}
        for r in db_rows:
            row = SplitRow(
                row_id=r["row_id"],
                record_id=r["record_id"],
                parent_row_id=r["parent_row_id"],
                level=r["level"],
                sort_order=r["sort_order"],
                project_name=r["project_name"] or "",
                cost_code=r["cost_code"] or "",
                split_amount=float(r["split_amount"] or 0.0),
                split_basis=r["split_basis"] or "",
                warning_flags=json.loads(r["warning_flags"] or "[]"),
                is_user_modified=bool(r["is_user_modified"]),
                recognized_project_id=_opt(r, "recognized_project_id") or "",
                recognized_project_state=_opt(r, "recognized_project_state") or "",
                recognized_project_name=_opt(r, "recognized_project_name") or "",
                recognized_cost_code=_opt(r, "recognized_cost_code") or "",
                recognized_cost_code_state=_opt(r, "recognized_cost_code_state") or "",
                recognized_cost_code_desc=_opt(r, "recognized_cost_code_desc") or "",
                contract_allocation=(json.loads(_opt(r, "contract_allocation") or "{}")
                    if isinstance(_opt(r, "contract_allocation"), str) else dict(_opt(r, "contract_allocation") or {})),
            )
            groups.setdefault(row.record_id, []).append(row)
        for rid, rows in groups.items():
            rows.sort(key=lambda r: r.sort_order)
            self._install(rid, rows)
