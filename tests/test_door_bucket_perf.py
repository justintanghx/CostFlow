"""修#13 (卡顿·门牌号分桶·2026-06-24): _normalized_core_hits 按门牌号收窄扫描范围, 算法等价。

原对每个 token 全量扫 _norm_core_choices(真库 469 条)各调 _doors_compatible(门牌号正则×2)。按门牌号
预分桶后, 有门牌号 token 只扫「同门牌号桶 + 无门牌号桶」。本测试守卫: 分桶版与全量版对各种 token 的
项目识别结果(matched/method/score/ambiguous)完全一致, 且不破 D5 门牌号边界(1381≠1374 Hampton)。

真库 oracle 已证 flag ON/OFF 4视角×19金额键同 sha256(234,867 单元格字节不变)。
flag PERF_NORM_CORE_DOOR_BUCKET (默认 1, =0 退回全量扫)。
"""

from __future__ import annotations

import costflow.project_map as pm
from costflow.project_map import Project, ProjectIndex


def _index():
    return ProjectIndex(
        [
            Project("S0069-00", "1152 & 1172 Pierce St", door_number="1152", is_parent=True),
            Project("S1000-00", "1374 Hampton Dr Sunnyvale", door_number="1374", is_parent=True),
            Project("S2000-00", "1381 Hampton Dr", door_number="1381", is_parent=True),
            Project("S3000-00", "9 Oak Avenue", door_number="9", is_parent=True),
            Project("S4000-00", "Hidden Door Project", door_number="", is_parent=True),
            Project("S5000-00", "1200 Sherwood Ave", door_number="1200", is_parent=True),
        ]
    )


_TOKENS = [
    "1152 Pierce",
    "1374 Hampton",
    "1381 Hampton",
    "9 Oak Avenue",
    "Hidden Door Project",
    "1200 Sherwood",
    "Pierce St",
    "Hampton",
    "nonexistent 9999 Foo",
    "",
]


def _resolved(idx, flag, monkeypatch):
    monkeypatch.setattr(pm, "_PERF_DOOR_BUCKET", flag)
    out = []
    for t in _TOKENS:
        m = idx.resolve_one(t)
        out.append(
            (
                t,
                getattr(m.matched, "project_id", None),
                m.method,
                round(float(m.score or 0.0), 4),
                tuple(p.project_id for p in (m.ambiguous or [])),
            )
        )
    return out


def test_door_bucket_resolution_equals_full_scan(monkeypatch):
    """分桶版(flag ON) 与全量扫描版(flag OFF) 对各种 token 的识别结果完全一致。"""
    idx = _index()
    on = _resolved(idx, True, monkeypatch)
    off = _resolved(idx, False, monkeypatch)
    assert on == off, f"门牌号分桶应与全量扫描逐项一致\nON ={on}\nOFF={off}"


def test_bucket_built_correctly():
    """有门牌号候选进对应门牌号桶, 无门牌号候选进 doorless 桶。"""
    idx = _index()
    assert any(p.project_id == "S4000-00" for _c, p in idx._norm_core_doorless), (
        "无门牌号项目应在 doorless 桶"
    )
    b1374 = idx._norm_core_by_door.get("1374", [])
    assert any(p.project_id == "S1000-00" for _c, p in b1374), "1374 桶应含 Hampton 1374"
    assert all(p.project_id != "S2000-00" for _c, p in b1374), "1374 桶不应含 1381 Hampton"


def test_door_boundary_preserved(monkeypatch):
    """修#13 不破 D5 门牌号边界: 1381 ≠ 1374 Hampton, 分桶后仍各认各的。"""
    idx = _index()
    monkeypatch.setattr(pm, "_PERF_DOOR_BUCKET", True)
    assert idx.resolve_one("1381 Hampton").matched.project_id == "S2000-00"
    assert idx.resolve_one("1374 Hampton").matched.project_id == "S1000-00"
