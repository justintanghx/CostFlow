"""科目视角不再残留旧「合约视角」/「合约规划」列(owner: 重复列+不再使用的列清理)。

旧 CONTRACT 合约视角被「合同台账」CONTRACT_LEDGER 替代后, 其列(contract_name 等)的
visible_modes 仍含 COST_CODE → 在科目视角列菜单里残留, 且 contract_name「合同名称」与
新列 subject_contract_names「合同名称」重复。全部退役后, 科目视角应: 无这些旧列, 「合同
名称」只剩一个(subject_contract_names)。
"""

from costflow.views.grid_columns import ViewMode, visible_columns

_DEAD = (
    "contract_name",
    "contract_total",
    "contract_amount",
    "contract_split_subject",
    "contract_split_amount",
    "contract_kind",
    "contract_standalone",
    "contract_planned_no",
    "contract_planned_name",
    "contract_planned",
    "incurred_dynamic_cost",
)


def test_cost_code_view_drops_legacy_contract_columns():
    keys = [c.key for c in visible_columns(ViewMode.COST_CODE, hidden_keys=set())]
    for dead in _DEAD:
        assert dead not in keys, f"科目视角残留旧列 {dead}"
    # 新的合同名列还在
    assert "subject_contract_names" in keys


def test_no_duplicate_contract_name_label_in_cost_code():
    labels = [c.label for c in visible_columns(ViewMode.COST_CODE, hidden_keys=set())]
    # 动态成本大改造 II R1: subject_contract_names 改名「合同名称」→「合同范围」; 旧重复列已退役。
    assert labels.count("合同名称") == 0
    assert labels.count("合同范围") == 1  # 只剩 subject_contract_names


def test_legacy_columns_retired_from_all_views():
    # 这些列彻底退役 → 任何视角的 visible_columns 都不含。
    for mode in ViewMode:
        keys = {c.key for c in visible_columns(mode, hidden_keys=set())}
        for dead in _DEAD:
            assert dead not in keys, f"{mode} 仍含已退役列 {dead}"
