"""READ-ONLY 验收: 合同口径「改前 → 改后」已发生对比(owner 2026-06-20 承诺口径)。

不碰生产: 拷贝真实库副本只读打开, 不启 Qt MainWindow。复用 diag_view_consistency 的加载机制。
应用: ①ContractIndex(合同识别叶子码+识别供应商名称+已签承诺额) ②流程向合同对齐(就地重识别) ③新承诺
口径 per(项目,叶子码)=max(承诺,实付)。对比旧口径(现生产)。给 owner 看数字认了才改产线(S5)。

用法: python scripts/diag_contract_caliber.py [DB_PATH]   (缺省 %APPDATA%\\CostFlow\\costflow.db)
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
except Exception:
    pass

import diag_view_consistency as D  # noqa: E402

from costflow.cost_rollup import contract_incurred_amount  # noqa: E402
from costflow.project_map import VendorResolver  # noqa: E402
from costflow.services.contract_index import build_contract_index  # noqa: E402


def run(db_path: str) -> int:
    copy = D._copy_db_readonly(db_path)
    if copy is None:
        print(f"DB not found: {db_path}")
        return 1
    ld = D.LoadedDB(copy)
    resolver = VendorResolver(ld.vendors)  # 与流程 recognize_vendors_if_missing 同款

    def pcanon(t):
        try:
            return ld.project_resolver.resolve_token(str(t or "")).project_name or str(t or "")
        except Exception:
            return str(t or "")

    ci = build_contract_index(ld.db, "local", ld.cost_codes, resolver, project_canon=pcanon)
    print(
        f"已签合同(项目,叶子码)桶: {len(ci.commitment_by_project_code)}  "
        f"已签总承诺额: {sum(ci.commitment_by_project_code.values()):,.2f}"
    )

    old = D._canonical_by_project(ld)  # 旧口径(现生产)
    ld.engine.set_contract_index(ci)
    changed = ld.engine.re_recognize_flows({r.record_id: r for r in ld.records})
    print(f"流程向合同对齐: 调整 {changed} 行识别码\n")

    rows = []
    stucco_now = 0
    for pid, info in old.items():
        name = info["name"]
        flat, _ = D._scoped_flat_for_project(ld, pid)
        commit = ci.commitment_for_project(name)
        newv = contract_incurred_amount(flat, {}, commitment_by_code=commit)
        rows.append((pid, name, info.get("budget", 0.0), info["incurred"], newv, newv - info["incurred"]))
        paid_codes = {str(getattr(sr, "recognized_cost_code", "") or "") for _r, sr in flat}
        stucco_now += sum(1 for c, a in commit.items() if a > 0 and c not in paid_codes)

    rows.sort(key=lambda r: -abs(r[5]))
    print(f"{'pid':<7}{'name':<26}{'预算':>13}{'旧已发生':>14}{'新已发生':>14}{'Δ':>13}")
    for pid, name, bud, o, n, d in rows[:20]:
        print(f"  {pid:<7}{name[:24]:<26}{bud:>13,.0f}{o:>14,.0f}{n:>14,.0f}{d:>13,.0f}")
    to = sum(r[3] for r in rows)
    tn = sum(r[4] for r in rows)
    print(f"\n全部项目 已发生合计: 旧 {to:,.2f} → 新 {tn:,.2f}  (Δ {tn - to:+,.2f})")
    print(f"新口径下「无流程但有承诺」的(项目,码)行(如 Stucco): {stucco_now}")
    return 0


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        os.environ.get("APPDATA", ""), "CostFlow", "costflow.db"
    )
    sys.exit(run(path))
