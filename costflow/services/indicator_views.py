"""指标分析(需求3)数据层 —— 大改造III C2。

各「单方」= 金额 ÷ 面积值; 金额走科目视角口径(presenter.subject_amounts_by_code), 面积走
cost_logic.area_value(owner 拍板的面积映射)。纯数据、可单测; 矩阵/竖表布局 + 控制器按项目 scoped
装配在后续步骤。
"""

from __future__ import annotations

import re

from ..cost_code_display import format_cost_code_display
from ..cost_logic import area_value, compute_area_metric

_CODE_PREFIX_RE = re.compile(r"^[Ss]\d{3,4}(?:-\d+)?")


def _norm_name(s: object) -> str:
    """项目名规范化(合并连续空白 + 小写)用于跨表松匹配。"""
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def build_name_to_code(rows: list) -> dict:
    """从项目主数据行 ``[{project_id, project_name}]`` 建「规范化项目名(地址) → 项目编码」映射。

    合同台账的 project_id 历史存的是地址名(如 "1374 Hampton Dr..."), 而面积/中文名按主数据编码
    (如 "S0042")索引; 用此映射把地址解析回编码, 否则合同单方项目名/面积全空(owner 反馈3)。
    """
    candidates: dict[str, set[str]] = {}
    for r in rows or []:
        try:
            code = str(r["project_id"]).strip()
            name = str(r["project_name"] or "").strip()
        except (KeyError, IndexError, TypeError):
            code = str((r or {}).get("project_id") or "").strip()
            name = str((r or {}).get("project_name") or "").strip()
        if name and code:
            candidates.setdefault(_norm_name(name), set()).add(code)
    # Project Name is the matching authority.  A duplicated name cannot be
    # resolved by whichever master row happened to be read first.
    return {name: next(iter(codes)) for name, codes in candidates.items() if len(codes) == 1}


def _lookup_project_name(norm_name: str, name_to_code: dict) -> str:
    if norm_name in name_to_code:
        return str(name_to_code[norm_name])
    for known_name in sorted((name_to_code or {}).keys(), key=len, reverse=True):
        suffix = known_name[len(norm_name) :].lstrip() if known_name.startswith(norm_name) else ""
        if suffix.startswith("(") or suffix.startswith("\uff08"):
            return str(name_to_code[known_name])
        if norm_name.startswith(f"{known_name} (") or norm_name.startswith(f"{known_name}（"):
            return str(name_to_code[known_name])
    return ""


def _text_key(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _amount_key(value: object):
    if value in (None, ""):
        return ""
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return _text_key(value)


def contract_unit_rates(
    contracts: list,
    areas_by_project: dict,
    names_by_project: dict | None = None,
    desc_by_code: dict | None = None,
    benchmark_by_contract: dict | None = None,
    combined_by_code: dict | None = None,
) -> list:
    """Contract unit-rate rows grouped by project and one Cost Code."""
    names_by_project = names_by_project or {}
    desc_by_code = desc_by_code or {}
    benchmark_by_contract = benchmark_by_contract or {}
    combined_by_code = combined_by_code or {}

    def _lookup(pid: str):
        info = areas_by_project.get(pid)
        if info is None:
            info = areas_by_project.get(_norm_name(pid))
        name = names_by_project.get(pid) or names_by_project.get(_norm_name(pid)) or str(pid)
        return (info or {}), name

    def _unique(values) -> str:
        out: list[str] = []
        seen: set[str] = set()
        for value in values:
            text = str(value or "").strip()
            key = text.casefold()
            if text and key not in seen:
                seen.add(key)
                out.append(text)
        return "/".join(out)

    grouped: dict[tuple[str, str], dict] = {}
    order: list[tuple[str, str]] = []
    seen_contracts: set[tuple] = set()
    for ct in contracts or []:
        cid = str(ct.get("id") or "")
        fallback_pid = str(ct.get("fallback_project_id") or "")
        lines = list(ct.get("lines") or [])
        if not lines:
            lines = [{"project_id": fallback_pid, "code": "", "amount": 0.0}]
        normalized_lines: list[tuple[str, str, object]] = []
        for ln in lines:
            pid = str(ln.get("project_id") or "").strip() or fallback_pid
            code = str(ln.get("code") or "").strip()
            normalized_lines.append((pid, code, ln.get("amount")))
        signature = (
            _text_key(ct.get("name")),
            _text_key(ct.get("vendor_name")),
            _amount_key(ct.get("amount")),
            _text_key(ct.get("signed_date")),
            _text_key(ct.get("remark")),
            tuple(sorted((_text_key(pid), _text_key(code), _amount_key(amount)) for pid, code, amount in normalized_lines)),
        )
        if signature in seen_contracts:
            continue
        seen_contracts.add(signature)
        for pid, code, amount_value in normalized_lines:
            key = (pid, code)
            if key not in grouped:
                grouped[key] = {
                    "project_id": pid,
                    "cost_code": code,
                    "amount": 0.0,
                    "contract_ids": [],
                    "contract_names": [],
                    "vendors": [],
                    "signed_dates": [],
                    "remarks": [],
                }
                order.append(key)
            row = grouped[key]
            amount = float(amount_value or 0.0)
            row["amount"] += amount
            row["contract_ids"].append(cid)
            row["contract_names"].append(str(ct.get("name") or ""))
            row["vendors"].append(str(ct.get("vendor_name") or ""))
            row["signed_dates"].append(str(ct.get("signed_date") or ""))
            row["remarks"].append(str(ct.get("remark") or ""))

    out: list = []
    for pid, code in order:
        row = grouped[(pid, code)]
        info, display_name = _lookup(pid)
        building = area_value(info, "建筑面积")
        living = area_value(info, "生活面积")
        contract_ids = [c for c in dict.fromkeys(row["contract_ids"]) if c]
        metric_key = f"{pid}|{code}"
        benchmark = str(benchmark_by_contract.get(metric_key) or "")
        if not benchmark and len(contract_ids) == 1:
            benchmark = str(benchmark_by_contract.get(contract_ids[0]) or "")
        bench_qty = area_value(info, benchmark) if benchmark else None
        amount = float(row["amount"] or 0.0)
        desc = desc_by_code.get(code, "")
        code_display = format_cost_code_display(
            code,
            descriptions_by_code=combined_by_code,
        )
        out.append(
            {
                "contract_id": contract_ids[0] if len(contract_ids) == 1 else metric_key,
                "contract_ids": contract_ids,
                "metric_key": metric_key,
                "project_id": pid,
                "cost_code": code,
                "contract_name": _unique(row["contract_names"]),
                "project_name": str(display_name or ""),
                "vendor_name": _unique(row["vendors"]),
                "signed_date": _unique(row["signed_dates"]),
                "remark": _unique(row["remarks"]),
                "contract_amount": amount,
                "cost_codes": [{"code": code, "desc": desc, "amount": amount}] if code else [],
                "cost_code_label": code_display.text,
                "cost_code_matched": code_display.matched,
                "desc_label": desc,
                "amount": amount,
                "building_area": building,
                "living_area": living,
                "amount_per_building": compute_area_metric(amount, building).value,
                "amount_per_living": compute_area_metric(amount, living).value,
                "benchmark": benchmark,
                "benchmark_qty": bench_qty,
                "amount_per_benchmark": (
                    compute_area_metric(amount, bench_qty).value if benchmark else None
                ),
            }
        )
    return out


def resolve_project_key(raw: object, name_to_code: dict, known_codes: set) -> str:
    """把合同台账里的项目标识(常是地址名, 偶带编码前缀)解析成项目主数据编码。

    顺序: 已是编码→原样; 规范化地址命中→编码; 剥掉前导编码前缀("S0042  560 Madrone…")再按
    地址命中→编码; 项目名后带括号补充范围时按括号前的标准项目名命中；取前导编码 token 若本身
    是已知编码。解析不出→原样返回(至少不崩, 面积留空)。
    """
    name_to_code = name_to_code or {}
    known_codes = known_codes or set()
    s = str(raw or "").strip()
    if not s or s in known_codes:
        return s
    n = _norm_name(s)
    matched = _lookup_project_name(n, name_to_code)
    if matched:
        return matched
    # 仅当前导 token 本身是「已知编码」才剥前缀("S0042  560 Madrone")——否则像 "S560 Main St"
    # 这种以 S+数字 开头的真实地址会被误剥成 "Main St" 再错配到别的项目(复核修, 防误解析)。
    m = _CODE_PREFIX_RE.match(s)
    if m and m.group(0) in known_codes:
        rest = _norm_name(s[m.end() :])
        matched = _lookup_project_name(rest, name_to_code)
        if matched:
            return matched
        return m.group(0)
    return s


def rollup_subject_amounts(own_amounts: dict, desc_by_code: dict | None = None) -> dict:
    """把 ``subject_amounts_by_code`` 的「每码 own 金额」按 Cost Code 层级卷成含父级层级小计的逐码金额。

    指标矩阵(建面/基准单方)owner 2026-06-12 拍板「全码表 + 缩进 + 父级显求和小计」(像科目视角)。
    口径与科目视角 ``_build_cost_code_view`` 完全一致: 已发生只从每码 own 原子向上求和；预算先
    去掉父子重复的小计预算，再向上展示；L1/L2/L3 分别按自己的完整卷起范围计算待发生与动态成本。
    三层结果范围重叠，不得相加。输入中的历史待发生和历史动态成本均不参与计算。
    父级行(层级小计)自动出现——即便字典里父级本期无 own 数据。

    ``own_amounts`` = ``{code: {budget, incurred, unincurred, dynamic, has_budget, desc, ...}}``
    (subject_amounts_by_code 输出, 已 scoped 单项目); ``desc_by_code`` 给纯父级补中文描述。
    返回 ``{code: {budget, incurred, unincurred, dynamic, has_budget, desc, fee_category}}``。纯函数。
    """
    from ..cost_rollup import budget_leaf_codes, hierarchy_rollup, three_cols_by_level

    own_amounts = own_amounts or {}
    desc_by_code = desc_by_code or {}
    own_incurred = {
        str(code): {"incurred": float(values.get("incurred") or 0.0)}
        for code, values in own_amounts.items()
    }
    budget_by_code = {
        str(code): float(values.get("budget") or 0.0)
        for code, values in own_amounts.items()
    }
    declared_budget_codes = {
        str(code)
        for code, values in own_amounts.items()
        if bool(values.get("has_budget", float(values.get("budget") or 0.0) != 0.0))
    }
    budget_codes = budget_leaf_codes(
        budget_by_code,
        declared_codes=declared_budget_codes,
    )
    target_codes = set(own_incurred) | set(budget_by_code)
    rolled_incurred = hierarchy_rollup(
        own_incurred,
        target_codes=target_codes,
        columns=("incurred",),
    )
    rolled_budget = hierarchy_rollup(
        {
            code: {"budget": budget_by_code.get(code, 0.0), "present": 1.0}
            for code in budget_codes
        },
        target_codes=target_codes,
        columns=("budget", "present"),
    )
    incurred_by_code = {
        code: float(values.get("incurred") or 0.0)
        for code, values in rolled_incurred.items()
    }
    budget_display_by_code = {
        code: float(values.get("budget") or 0.0)
        for code, values in rolled_budget.items()
    }
    budget_presence_by_code = {
        code: bool(values.get("present")) for code, values in rolled_budget.items()
    }
    override_by_code = {
        str(code): values.get("override")
        for code, values in own_amounts.items()
        if values.get("override") is not None
        and str(values.get("override")).strip() != ""
    }
    display_by_code = three_cols_by_level(
        incurred_by_code,
        budget_display_by_code,
        budget_presence_by_code=budget_presence_by_code,
        unincurred_override_by_code=override_by_code,
        target_codes=target_codes,
    )

    out: dict = {}
    for code in set(rolled_incurred) | set(rolled_budget) | set(display_by_code):
        src = own_amounts.get(code, {})
        budget = budget_display_by_code.get(code, 0.0)
        incurred = incurred_by_code.get(code, 0.0)
        unincurred, overrun, surplus, dynamic = display_by_code.get(
            code,
            (None, None, None, incurred),
        )
        out[code] = {
            "budget": budget,
            "incurred": incurred,
            "unincurred": round(float(unincurred or 0.0), 2),
            "unincurred_display": unincurred,
            "overrun_display": overrun,
            "surplus_display": surplus,
            "dynamic": dynamic,
            "dynamic_display": dynamic,
            "has_budget": budget_presence_by_code.get(code, False),
            "desc": src.get("desc") or desc_by_code.get(code, ""),
            "fee_category": src.get("fee_category", ""),
        }
    return out


def area_unit_rates_for_project(code_amounts: dict, info_values: dict) -> dict:
    """单个项目「建面单方」逐码值: 预算/动态 + 建面单方(÷建筑面积) + 生活面积单方(÷生活面积)。

    ``code_amounts`` = ``{code: {budget, dynamic, desc, ...}}``(subject_amounts_by_code 输出, 已 scoped
    该项目); ``info_values`` = 该项目 project_info_values。返回 ``{code: {desc, budget,
    budget_per_building, budget_per_living, dynamic, dynamic_per_building, dynamic_per_living}}``。
    单方分母(面积)为 0/缺失时该单方为 None(不可算)。
    """
    building = area_value(info_values, "建筑面积")
    living = area_value(info_values, "生活面积")
    out: dict = {}
    for code, a in (code_amounts or {}).items():
        budget = a.get("budget", 0.0) or 0.0
        dynamic = a.get("dynamic", 0.0) or 0.0
        out[code] = {
            "desc": a.get("desc", ""),
            "budget": budget,
            "budget_per_building": compute_area_metric(budget, building).value,
            "budget_per_living": compute_area_metric(budget, living).value,
            "dynamic": dynamic,
            "dynamic_per_building": compute_area_metric(dynamic, building).value,
            "dynamic_per_living": compute_area_metric(dynamic, living).value,
        }
    return out


def benchmark_unit_rates_for_project(code_amounts: dict, info_values: dict, benchmark: str) -> dict:
    """单个项目「基准单方」逐码值(基准指标 = 用户选的面积类型, 基准工程量 = 该面积值)。

    返回 ``{code: {desc, benchmark_qty, budget, budget_per_benchmark, dynamic, dynamic_per_benchmark}}``。
    """
    qty = area_value(info_values, benchmark)
    out: dict = {}
    for code, a in (code_amounts or {}).items():
        budget = a.get("budget", 0.0) or 0.0
        dynamic = a.get("dynamic", 0.0) or 0.0
        out[code] = {
            "desc": a.get("desc", ""),
            "benchmark_qty": qty,
            "budget": budget,
            "budget_per_benchmark": compute_area_metric(budget, qty).value,
            "dynamic": dynamic,
            "dynamic_per_benchmark": compute_area_metric(dynamic, qty).value,
        }
    return out


def _contract_unit_rates_legacy(
    contracts: list,
    areas_by_project: dict,
    names_by_project: dict | None = None,
    desc_by_code: dict | None = None,
    benchmark_by_contract: dict | None = None,
    combined_by_code: dict | None = None,
) -> list:
    """「合同单方」逐行 —— 一行 = 一个(合同 × 项目)(owner 拍板, 非每 Cost Code 一行)。

    合同台账 line 现带 ``project_id``(多项目合同), 故按项目分组: 一份合同跨 2 项目 → 2 行;
    每行金额 = 该项目下各 Cost Code line 拆分金额之和(合同拆分 Cost Code 金额)。

    入参(已规范成纯 dict, 便于单测; 控制器把 ContractLedgerDAO 行适配成此形):
    - ``contracts`` = ``[{id, name(合同范围), vendor_name, signed_date, remark, amount(合同金额),
      fallback_project_id, lines:[{code, amount, project_id}]}]``;
    - ``areas_by_project`` = ``{project_id: project_info_values}``(面积走 area_value, 与项目信息同口径);
    - ``names_by_project`` = ``{project_id: 中文项目名}``;
    - ``desc_by_code`` = ``{cost_code: 科目中文描述}``;
    - ``benchmark_by_contract`` = ``{contract_id: 面积类型}``(其他指标单方的基准, 用户逐合同可选)。

    每行返回: contract_id/project_id/contract_name/project_name/vendor_name/signed_date/remark/
    contract_amount/cost_codes(``[{code, desc, amount}]``)/cost_code_label/desc_label/amount(拆分合计)/
    building_area/living_area/amount_per_building/amount_per_living/benchmark/benchmark_qty/
    amount_per_benchmark。面积为 0/缺失时该单方为 None(不可算)。
    """
    names_by_project = names_by_project or {}
    desc_by_code = desc_by_code or {}
    benchmark_by_contract = benchmark_by_contract or {}
    combined_by_code = combined_by_code or {}

    def _lookup(pid: str):
        """按项目键取(面积值, 中文名)。owner #22: 直接按项目名匹配——合同台账存的项目文本(地址/
        项目名)既可能是主数据编码、也可能是项目名, 故先按原键取, 取不到再按规范化名取(areas/names
        由控制器同时按编码与规范化名建键)。避开「地址→编码」桥的边角(如 "S560 Main St" 误剥前缀)。"""
        info = areas_by_project.get(pid)
        if info is None:
            info = areas_by_project.get(_norm_name(pid))
        name = names_by_project.get(pid) or names_by_project.get(_norm_name(pid)) or str(pid)
        return (info or {}), name

    out: list = []
    for ct in contracts or []:
        cid = str(ct.get("id") or "")
        fallback_pid = str(ct.get("fallback_project_id") or "")
        # 明细按项目分组(保持出现顺序); 行内 project_id 为空(历史单项目合同)→回退合同首项目。
        by_project: dict = {}
        order: list = []
        for ln in ct.get("lines") or []:
            pid = str(ln.get("project_id") or "").strip() or fallback_pid
            if pid not in by_project:
                by_project[pid] = []
                order.append(pid)
            by_project[pid].append(ln)
        if not order:  # 合同暂无明细 → 仍出一行(用回退项目, 金额 0), 让合同可见。
            order = [fallback_pid]
            by_project[fallback_pid] = []
        benchmark = str(benchmark_by_contract.get(cid) or "")
        for pid in order:
            codes: list = []
            amount = 0.0
            for ln in by_project.get(pid, []):
                code = str(ln.get("code") or "")
                amt = float(ln.get("amount") or 0.0)
                amount += amt
                codes.append({"code": code, "desc": desc_by_code.get(code, ""), "amount": amt})
            info, display_name = _lookup(pid)
            building = area_value(info, "建筑面积")
            living = area_value(info, "生活面积")
            bench_qty = area_value(info, benchmark) if benchmark else None
            displays = [
                format_cost_code_display(
                    c["code"],
                    descriptions_by_code=combined_by_code,
                )
                for c in codes
                if c["code"]
            ]
            out.append(
                {
                    "contract_id": cid,
                    "project_id": pid,
                    "contract_name": str(ct.get("name") or ""),
                    "project_name": str(display_name or ""),
                    "vendor_name": str(ct.get("vendor_name") or ""),
                    "signed_date": str(ct.get("signed_date") or ""),
                    "remark": str(ct.get("remark") or ""),
                    "contract_amount": ct.get("amount"),
                    "cost_codes": codes,
                    # item6: 合同单方「对应Cost Code」也显 combined(code␠英文描述), 与科目视角一致。
                    "cost_code_label": "/".join(display.text for display in displays),
                    "cost_code_matched": all(display.matched for display in displays),
                    "desc_label": "/".join(c["desc"] for c in codes if c["desc"]),
                    "amount": amount,
                    "building_area": building,
                    "living_area": living,
                    "amount_per_building": compute_area_metric(amount, building).value,
                    "amount_per_living": compute_area_metric(amount, living).value,
                    "benchmark": benchmark,
                    "benchmark_qty": bench_qty,
                    "amount_per_benchmark": (
                        compute_area_metric(amount, bench_qty).value if benchmark else None
                    ),
                }
            )
    return out
