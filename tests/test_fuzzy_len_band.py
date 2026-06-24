"""修#19 (卡顿·成本码模糊匹配长度带预筛·2026-06-24): 算法等价裁判。

冷识别头号热点: difflib 对每个**非子串**候选先算 real_quick_ratio=2*min(la,lb)/(la+lb)(只看长度的
上界), < 阈值即 continue。本优化用候选长度直接判这个上界, 跳过 set_seq1+difflib 调用——与原 continue
逐字等价。子串候选(任意长度)永不被长度跳过。

本测试守卫: 各种 (cost_code, detail) 输入下, flag ON(长度带) 与 OFF(逐候选算 difflib 上界) 的识别
结果 (code, desc_zh, state) 完全一致。真库 oracle 另证 4视角×19金额键同 sha256。
flag COSTFLOW_FUZZY_LEN_BAND (默认 1, =0 退回)。
"""

from __future__ import annotations

import costflow.services.budget_recognition as br
from costflow.cost_code import CostCodeEntry, CostCodeIndex


def _make_index():
    return CostCodeIndex(
        [
            CostCodeEntry("04-42-0010", "Framing", desc_zh="框架"),
            CostCodeEntry("04-42-0020", "Framing Labor", desc_zh="框架人工"),
            CostCodeEntry("26-05-0010", "Electrical Wiring and Conduit Installation", desc_zh="电气布线及管道安装"),
            CostCodeEntry("09-24-0000", "Stucco", desc_zh="灰泥"),
            CostCodeEntry("03-30-0000", "Cast-In-Place Concrete Foundation Walls", desc_zh="现浇混凝土基础墙"),
            CostCodeEntry("07-24-0000", "Exterior Insulation and Finish Systems", desc_zh="外保温饰面系统"),
            CostCodeEntry("06-11-0010", "Wood Framing", desc_zh="木框架"),
            CostCodeEntry("22-11-0000", "Plumbing", desc_zh="管道"),
            CostCodeEntry("01-00-0000", "General Requirements", desc_zh="一般要求"),
        ]
    )


# 覆盖: 码精确命中 / 子串命中(短码长文本/长码短文本) / 近阈值模糊 / 长短悬殊 / 无命中 / 空。
_INPUTS = [
    ("04-42-0010", ""),
    ("006-1110 Framing Labor", "wood framing for the second floor deck"),
    ("Framing", "framing"),
    ("Electrical", "electrical wiring and conduit install on level 3"),
    ("Stucco exterior", "apply stucco to exterior walls north side"),
    ("concrete foundation", "cast in place concrete foundation walls poured"),
    ("eifs", "exterior insulation finish system installation"),
    ("plumb", "rough plumbing for bathrooms"),
    ("xyz nonsense unmatched gibberish", "totally unrelated text 12345"),
    ("", "framing labor"),
    ("a", "Framing"),  # 极短文本
    ("General Requirements general requirements " * 4, "site overhead"),  # 极长文本
    ("Wood", "wood"),
    ("09-24-0000 Stucco", "stucco work"),
]


def _recognize(flag, monkeypatch):
    monkeypatch.setattr(br, "_FUZZY_LEN_BAND", flag)
    idx = _make_index()  # 全新 index → 全新 memo, 不串
    return [br.recognize_split_cost_code(cc, dt, idx) for cc, dt in _INPUTS]


def test_fuzzy_len_band_equals_full_scan(monkeypatch):
    """长度带(ON) 与逐候选算 difflib 上界(OFF) 对各种输入识别结果完全一致。"""
    on = _recognize(True, monkeypatch)
    off = _recognize(False, monkeypatch)
    for i, (a, b) in enumerate(zip(on, off, strict=True)):
        assert a == b, f"输入#{i} {_INPUTS[i]!r} 识别不一致: ON={a} OFF={b}"


def test_len_band_real_quick_ratio_formula():
    """长度带用的 2*min/(la+lb) 与 difflib.SequenceMatcher.real_quick_ratio 逐值相同。"""
    from difflib import SequenceMatcher

    for a, b in [("framing", "framing labor"), ("x", "general requirements"), ("abcdef", "abc"),
                 ("same", "same"), ("a" * 50, "bb")]:
        sm = SequenceMatcher(None, a, b)
        la, lb = len(a), len(b)
        inline = 2.0 * min(la, lb) / (la + lb)
        assert abs(inline - sm.real_quick_ratio()) < 1e-12, f"{a!r},{b!r}: {inline} vs {sm.real_quick_ratio()}"
