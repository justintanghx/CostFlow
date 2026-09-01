"""bug 修复(owner 2026-06-23): 动态成本报告/成本后评估/指标 跨项目串数据。

真凶: ``_v2_subject_amounts_by_project`` 把**全局**(所有项目)的合同承诺额(commitment_by_code, 按码聚合)
当成每个项目的承诺 → 每个项目的快照/指标把别项目同码的合同算到自己头上(真实库 560 Madrone 一栋房
动态成本被灌成 4414 万; 其 03-00-0000 显示 872 万=全部项目 Foundation 合同之和, 而它自己没有 Foundation
合同)。修=循环里逐项目把合同上下文 scope 到本项目(commitment_for_project)。本测试钉住该 scope。
"""

from costflow.app.controllers.grid_controller import GridMixin
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views import presenter as _presenter

_CODE = "06-11-0010"


class _FakeCI:
    """最小承诺索引: commitment_for_project(name) 返回该项目自己的 {码: 承诺额}(与真 ContractIndex 同口径)。"""

    def __init__(self, by_proj_code):
        self._m = by_proj_code  # {(归一项目名, 码): 承诺额}

    def commitment_for_project(self, project):
        key = str(project or "").strip().casefold()
        return {code: amt for (p, code), amt in self._m.items() if p == key}


class _Result:
    ambiguous_row_ids: set = set()
    contract_names_by_code: dict = {}
    incurred_by_code: dict = {}
    incurred_by_project_code: dict = {}


class _FakeWin(GridMixin):
    """只实现 _v2_subject_amounts_by_project 真正会调到的那几个方法, 其余走真实代码路径。"""

    def __init__(self, engine, cost_codes, ci):
        self._costflow_split_engine = engine
        self._costflow_cost_codes = cost_codes
        self._ci = ci
        self.scopes = []

    def _v2_inject_off_process(self, records):
        return records

    def _v2_ensure_splits_for_records(self, records):
        return None

    def _v2_build_contracts_by_row(self, engine, records, hide_split_row_ids=None):
        # ★模拟 bug 触发条件: 把**全局**(所有项目)承诺当上下文(码 _CODE 合计=1000+9000=10000)。
        # 若修复缺失, 每个项目都会拿到 max(10000, 实付) → 串数据。
        _presenter.set_contract_match_context({}, set(), {}, commitment_by_code={_CODE: 10000.0})
        return {}

    def _v2_load_budgets(self):
        return {}

    def _v2_analysis_overrides(self):
        return {}

    def _v2_build_commitment_index(self):
        return self._ci

    def _v2_compute_contract_match(self, engine):
        return _Result()

    def _v2_scoped_contract_maps(self, result, inscope):
        # ★Owner 2026-06-24 加 dicts_by_code 第三返回(科目视角合同范围列 metadata 补漏)。
        self.scopes.append(inscope)
        return {}, {}, {}

    def _v2_commitment_by_code(self, scope):
        return None

    def _v2_load_project_budgets_by_code(self, pids):
        return {}


def _rec(rid, addr, amount, deny=False):
    from costflow.dynamic_cost import INCLUDE_IN_DYNAMIC_COL

    raw = {
        "sw_project_addr": addr,
        "amount": amount,
        "flow_type": "Speed Lark",
        "status": "Approved",
        "sw_cost_code": _CODE,
    }
    derived = {INCLUDE_IN_DYNAMIC_COL: "否"} if deny else {}
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw), derived=derived)


def test_per_project_commitment_not_cross_contaminated(qapp):
    cc = CostCodeIndex([CostCodeEntry(_CODE, "Framing Labor", desc_zh="框架人工", level=3)])
    proj = ProjectIndex(
        [
            Project("A1", "924 Magnolia Dr", door_number="924", is_parent=True),
            Project("B1", "560 Madrone Ave", door_number="560", is_parent=True),
        ]
    )
    eng = SplitEngine(proj, cc)
    recs = [_rec(1, "924 Magnolia Dr", "200"), _rec(2, "560 Madrone Ave", "300")]
    for r in recs:
        eng.rows_by_record[r.record_id] = eng.auto_split(r)

    # 各项目自己的合同承诺: A=1000, B=9000(同一码 _CODE); 全局合计=10000(buggy 上下文用它)。
    ci = _FakeCI(
        {
            ("924 magnolia dr", _CODE): 1000.0,
            ("560 madrone ave", _CODE): 9000.0,
        }
    )
    win = _FakeWin(eng, cc, ci)
    out = win._v2_subject_amounts_by_project(recs)

    # A 只能拿自己的承诺(max(1000, 实付200)=1000), 绝不是全局 10000。
    assert out["A1"][_CODE]["incurred"] == 1000.0
    # B 只能拿自己的承诺(max(9000, 实付300)=9000), 绝不是全局 10000。
    assert out["B1"][_CODE]["incurred"] == 9000.0
    # 双保险: 没有任何项目拿到全局 10000(= 串数据的特征值)。
    assert out["A1"][_CODE]["incurred"] != 10000.0
    assert out["B1"][_CODE]["incurred"] != 10000.0
    # 每项目临时收窄后，必须用 None 显式恢复全局上下文；空集现在代表已验证空范围。
    assert win.scopes == [
        {"924 magnolia dr"},
        {"560 madrone ave"},
        None,
    ]


def test_report_path_excludes_deny_flows(qapp):
    # owner 2026-06-23: 报告/指标矩阵(_v2_subject_amounts_by_project)也要排除「是否计入动态=否」的流程。
    cc = CostCodeIndex([CostCodeEntry(_CODE, "Framing Labor", desc_zh="框架人工", level=3)])
    proj = ProjectIndex([Project("A1", "924 Magnolia Dr", door_number="924", is_parent=True)])
    eng = SplitEngine(proj, cc)
    recs = [
        _rec(1, "924 Magnolia Dr", "100"),  # 计入
        _rec(2, "924 Magnolia Dr", "200", deny=True),  # 「否」, 不计入
    ]
    for r in recs:
        eng.rows_by_record[r.record_id] = eng.auto_split(r)
    # 无合同承诺(空索引) → 已发生 = 仅「是」流程实付 = 100, 不含「否」的 200。
    win = _FakeWin(eng, cc, _FakeCI({}))
    out = win._v2_subject_amounts_by_project(recs)
    assert out["A1"][_CODE]["incurred"] == 100.0
