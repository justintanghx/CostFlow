"""供应商「承包范围」导入的名称匹配规划(修复批 条4) —— 纯函数, 无 Qt / 无 openpyxl。

owner 反馈: 旧版导入承包范围只用 **精确**(casefold)名称匹配已有供应商, 对不上的整行丢掉,
几百行只进 25 个。本模块把「(供应商名, 承包范围)」行规划成三类:

1. **精确**: 名称(casefold)与已有供应商完全相同。
2. **模糊**: 经 ``VendorIndex.resolve_one``(规范化 / 缩略词 / 词重叠 / 序列相似, 阈值见 project_map)
   命中且非多义。
3. **新增**: 都不中 → 规划为新供应商(vid 用与 ``MasterDataMirrorDAO.upsert_vendor`` 同款的
   规范化名生成, 保证再次导入同名时收敛到同一行、不重复建)。

多义(ambiguous)不猜, 收集起来让 owner 手动处理。落库(upsert_vendor / set_vendor_scope)与
高亮(条27)在控制器, 保持本层可单测。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Sequence, Tuple

from ..project_map import Vendor, VendorIndex


@dataclass
class VendorScopeAssign:
    """一条「把某承包范围写到某供应商」的规划。kind ∈ {exact, fuzzy, new}。"""

    vendor_id: str
    vendor_name: str
    scope: str
    kind: str


@dataclass
class VendorScopePlan:
    assignments: List[VendorScopeAssign] = field(default_factory=list)
    new_vendors: List[Tuple[str, str]] = field(default_factory=list)  # (vid, name) 需先 upsert
    ambiguous: List[str] = field(default_factory=list)  # 多义名称(不猜, 报告给 owner)

    @property
    def n_exact(self) -> int:
        return sum(1 for a in self.assignments if a.kind == "exact")

    @property
    def n_fuzzy(self) -> int:
        return sum(1 for a in self.assignments if a.kind == "fuzzy")

    @property
    def n_new(self) -> int:
        return sum(1 for a in self.assignments if a.kind == "new")


def plan_vendor_scope_import(
    pairs: Sequence[Tuple[str, str]],
    vendors: Sequence[Vendor],
    *,
    new_vendor_id: Callable[[str], str],
) -> VendorScopePlan:
    """把 ``pairs``=[(供应商名, 承包范围)] 规划成精确/模糊/新增三类。

    - ``vendors``: 现有标准供应商(用于精确 + 构建 ``VendorIndex`` 做模糊)。
    - ``new_vendor_id(name) -> vid``: 新供应商的 id 生成器(传 ``db._normalize_master_name``,
      与 ``upsert_vendor`` 缺省 vid 一致 → 再导入同名收敛同一行)。

    同一目标供应商被多行命中时取**最后一个非空**承包范围(后者覆盖前者)。空名/空范围跳过。
    """
    index = VendorIndex(list(vendors))
    by_name = {v.name.strip().casefold(): v.vendor_id for v in vendors if v.name.strip()}
    created: dict[str, str] = {}  # 本批内已新建的 casefold名 → vid(供后续同名行复用, 不重复新建)
    plan = VendorScopePlan()
    seen: dict[str, VendorScopeAssign] = {}  # vid → 已规划项(同 vid 覆盖 scope)

    def _assign(vid: str, name: str, scope: str, kind: str) -> None:
        if vid in seen:
            if scope:
                seen[vid].scope = scope  # 后者覆盖
            return
        a = VendorScopeAssign(vendor_id=vid, vendor_name=name, scope=scope, kind=kind)
        seen[vid] = a
        plan.assignments.append(a)

    for raw_name, raw_scope in pairs:
        vname = str(raw_name or "").strip()
        scope = str(raw_scope or "").strip()
        if not vname or not scope:
            continue
        folded = vname.casefold()
        vid = by_name.get(folded)
        if vid is not None:
            _assign(vid, vname, scope, "exact")
            continue
        if folded in created:
            _assign(created[folded], vname, scope, "new")
            continue
        res = index.resolve_one(vname)
        if res.state in ("confirmed", "suggested") and res.vendor_id:
            _assign(res.vendor_id, res.vendor_name or vname, scope, "fuzzy")
            continue
        if res.state == "ambiguous":
            plan.ambiguous.append(vname)
            continue
        # unmatched → 规划新增供应商。
        new_vid = str(new_vendor_id(vname) or "").strip() or folded
        created[folded] = new_vid
        plan.new_vendors.append((new_vid, vname))
        _assign(new_vid, vname, scope, "new")

    return plan
