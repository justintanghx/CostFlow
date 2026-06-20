"""只读诊断: 合同台账 合同拆分项目 / 合同拆分Cost Code —— 当前存值 vs 流程同款识别。

不改库(copy 到 temp, mode=ro)。给 owner 看「合同拆分项目」「合同拆分Cost Code」现在错在哪、
按流程识别函数应是什么。
"""

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ORG = "local"


def _copy_ro(src):
    tmp = tempfile.mkdtemp(prefix="ledger_recog_")
    dst = os.path.join(tmp, "costflow.db")
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(src + suf):
            shutil.copy2(src + suf, dst + suf)
    return dst


def _candidates():
    out = []
    ad = os.environ.get("APPDATA", "")
    if ad:
        out.append(os.path.join(ad, "CostFlow", "costflow.db"))
    out.append(
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "costflow.db"
        )
    )
    return [p for p in out if os.path.exists(p)]


def main(argv):
    paths = argv or _candidates()
    if not paths:
        print("no DB found")
        return 1
    src = paths[0]
    print(f"DB: {src}")
    dst = _copy_ro(src)

    from costflow.cost_code import load_cost_codes_from_db
    from costflow.db import ContractLedgerDAO, Database
    from costflow.master_data_sync import load_projects_from_db
    from costflow.project_map import ProjectResolver, recognize_split_project
    from costflow.services.budget_recognition import (
        recognize_contract_leaf_code,
        recognize_contract_scope,
    )

    db = Database(dst)
    cost_codes = load_cost_codes_from_db(db, ORG)
    projects = load_projects_from_db(db, ORG)
    resolver = ProjectResolver(projects)

    contracts = ContractLedgerDAO(db).list_with_lines(ORG)
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_ledger_recog.txt")
    L = [f"DB: {src}", f"合同 {len(contracts)} 份", ""]

    up = 0  # section(-0000/空) → 叶子 (改进)
    down = 0  # 已是具体叶子 → 被降级成 section(-0000) (★会丢精度)
    same = 0  # 不变
    cross = 0  # 具体叶子 → 另一个具体叶子
    unrec = 0  # 流程也识别不出
    code_total = 0
    proj_state = {"confirmed": 0, "suggested": 0, "ambiguous": 0, "unmatched": 0, "ignored": 0}
    down_examples, cross_examples, unrec_examples = [], [], []
    nonconfirm_examples = []
    for contract, lines in contracts:
        name = str(contract["contract_name"] or "")
        try:
            method = str(contract["contracting_method"] or "")
        except (KeyError, IndexError):
            method = ""
        head_pid = str(contract["project_id"] or "")
        pres = resolver.resolve_token(head_pid)
        st = pres.state if pres.state in proj_state else "unmatched"
        proj_state[st] += 1
        if st != "confirmed" and len(nonconfirm_examples) < 15:
            nonconfirm_examples.append(
                f"    项目名称={head_pid[:30]:<30} → {st} (显示={pres.project_name or head_pid})"
            )
        for ln in lines:
            code_total += 1
            scc = str(ln["scope_cost_code"] or "")
            leaf, _d = recognize_contract_leaf_code(scc, method, name, cost_codes)
            stored_is_leaf = bool(scc) and not scc.endswith("-0000")
            if not leaf:
                unrec += 1
                if len(unrec_examples) < 8:
                    unrec_examples.append(
                        f"    [{name[:24]:<24}] 存码={scc or '(空)':<12} 方式={method[:14]}"
                    )
            elif leaf == scc:
                same += 1
            elif not stored_is_leaf:
                up += 1  # section/空 → 叶子
            elif leaf.endswith("-0000"):
                down += 1  # 具体叶子 → section
                if len(down_examples) < 12:
                    down_examples.append(
                        f"    [{name[:24]:<24}] 存码={scc:<12} → 降级={leaf:<12} 方式={method[:14]}"
                    )
            else:
                cross += 1  # 叶子 → 另一叶子
                if len(cross_examples) < 12:
                    cross_examples.append(
                        f"    [{name[:24]:<24}] 存码={scc:<12} → {leaf:<12} 方式={method[:14]}"
                    )

    L.append("=== #1 合同拆分Cost Code: 当前存码 vs 流程+承包方式识别叶子 ===")
    L.append(f"明细行 {code_total} 条:")
    L.append(f"  section/空 → 叶子 (改进, 正是要的): {up}")
    L.append(f"  不变: {same}")
    L.append(f"  ★具体叶子 → 被降级成 section(-0000) (会丢精度, 需定夺): {down}")
    L.append("\n".join(down_examples))
    L.append(f"  具体叶子 → 另一个具体叶子: {cross}")
    L.append("\n".join(cross_examples))
    L.append(f"  流程也识别不出 (需 owner 台账补码/补名): {unrec}")
    L.append("\n".join(unrec_examples))
    L.append("")
    L.append("=== #2 合同拆分项目: 头项目 token 在主数据 resolve 的状态 ===")
    L.append(f"  {proj_state}")
    L.append("  非 confirmed 的样本(suggested=模糊匹配可能错; unmatched=显示原始串):")
    L.append("\n".join(nonconfirm_examples))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    print(f"written {out_path}")
    print(L[-1])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
