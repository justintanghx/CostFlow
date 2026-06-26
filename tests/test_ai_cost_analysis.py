"""云端 AI 造价分析后端纯逻辑(owner 大改造III, 2026-06-24; 金额口径返工 2026-06-25)。

用假 vision_fn/chat_fn(不连网关)覆盖:
  - parse_stage1 坏 JSON 容错 + 正常解析(含 project 字段);
  - narrow_candidates 按章节窄化 + 命中 0 回退全量(漏码兜底);
  - parse_stage2 配码核验闸(字典外码 → 留空但不丢金额; 字典内码 → 保留)+ project 透传;
  - apply_ai_cost_split 单科目落 L0 / 多科目落 L3(真 SplitEngine + 小 record):
      ★Σ叶子 == flow_amount(锚流程额, 差吸收到末项)、空码也落、识别码贴上;
      ★多项目(rows 含多 project)→ 多 branch, 各项目识别名回填;
  - analyze_one 两段串接(假 fn 返回固定 JSON, 透传 flow_amount)。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex
from costflow.schema import Record
from costflow.services.ai_cost_analysis import (
    CostItem,
    analyze_one,
    apply_ai_cost_split,
    build_stage1_prompt_text,
    build_stage1_prompt_vision,
    build_stage2_messages,
    narrow_candidates,
    parse_stage1,
    parse_stage2,
    read_attachment_payload,
)
from costflow.split_engine import SplitEngine


def _dict_index() -> CostCodeIndex:
    return CostCodeIndex(
        [
            CostCodeEntry("03-30-0010", "Concrete Slab", scope_en="slab on grade"),
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工"),
            CostCodeEntry("09-90-0010", "Paint Materials", scope_en="interior paint"),
            CostCodeEntry("26-05-0010", "Electrical Rough", scope_en="romex panel"),
        ]
    )


# ---------------------------------------------------------------------------
# 段一解析
# ---------------------------------------------------------------------------


class ParseStage1Test(unittest.TestCase):
    def test_bad_json_returns_empty(self):
        items, total = parse_stage1("totally not json")
        self.assertEqual(items, [])
        self.assertIsNone(total)

    def test_empty_string(self):
        self.assertEqual(parse_stage1(""), ([], None))

    def test_valid_items_and_total_with_fence_and_prose(self):
        reply = (
            "好的：\n```json\n"
            '{"total":"1,234.50","items":['
            '{"desc":"80lb concrete bag","project":"924 Magnolia Dr","division":"3",'
            '"category":"混凝土","location":"室内","amount":"500"},'
            '{"desc":"romex 12/2","division":"26","category":"电气",'
            '"location":"室内","amount":734.5}]}'
            "\n```"
        )
        items, total = parse_stage1(reply)
        self.assertEqual(total, 1234.5)
        self.assertEqual(len(items), 2)
        # division 归一: "3" → "03"; project 解析(看到才填, 第二笔空)。
        self.assertEqual(items[0].division, "03")
        self.assertEqual(items[0].project, "924 Magnolia Dr")
        self.assertEqual(items[0].amount_incl_tax, 500.0)
        self.assertEqual(items[1].division, "26")
        self.assertEqual(items[1].project, "")
        self.assertEqual(items[1].amount_incl_tax, 734.5)

    def test_non_dict_json(self):
        # 段一应是对象; 顶层数组 → _extract_json_object 抠不到 {...} → 空。
        self.assertEqual(parse_stage1("[1,2,3]"), ([], None))


# ---------------------------------------------------------------------------
# 章节窄化
# ---------------------------------------------------------------------------


class NarrowCandidatesTest(unittest.TestCase):
    def test_narrows_by_division(self):
        idx = _dict_index()
        narrowed = narrow_candidates(idx, {"03", "26"})
        codes = {e.code for e in narrowed.ordered}
        self.assertEqual(codes, {"03-30-0010", "26-05-0010"})

    def test_normalizes_one_digit_division(self):
        # division "6" 应匹配 "06-11-0010"。
        narrowed = narrow_candidates(_dict_index(), {"6"})
        self.assertEqual({e.code for e in narrowed.ordered}, {"06-11-0010"})

    def test_zero_hits_falls_back_to_full(self):
        idx = _dict_index()
        narrowed = narrow_candidates(idx, {"99"})  # 没有 99 章节
        self.assertEqual(len(narrowed.ordered), len(idx.ordered))

    def test_empty_divisions_returns_full(self):
        idx = _dict_index()
        self.assertIs(narrow_candidates(idx, set()), idx)


# ---------------------------------------------------------------------------
# 段二解析 + 配码核验闸
# ---------------------------------------------------------------------------


class ParseStage2Test(unittest.TestCase):
    def test_in_dict_code_kept(self):
        idx = _dict_index()
        reply = (
            '{"rows":[{"project":"924 Magnolia Dr","code":"03-30-0010","amount":500,'
            '"location":"室内"}],"total":500,"advice":"ok"}'
        )
        out = parse_stage2(reply, idx)
        self.assertEqual(
            out["rows"],
            [
                {
                    "project": "924 Magnolia Dr",
                    "code": "03-30-0010",
                    "amount": 500.0,
                    "location": "室内",
                }
            ],
        )
        self.assertEqual(out["total"], 500.0)
        self.assertEqual(out["advice"], "ok")
        self.assertEqual(out["warnings"]["out_of_dict"], 0)

    def test_out_of_dict_code_blanked_but_amount_kept(self):
        idx = _dict_index()
        reply = '{"rows":[{"code":"99-99-9999","amount":777.0,"location":"室外红线场内"}]}'
        out = parse_stage2(reply, idx)
        # 字典外码 → code 置空, **金额保留**(不丢钱); project 缺省空。
        self.assertEqual(
            out["rows"], [{"project": "", "code": "", "amount": 777.0, "location": "室外红线场内"}]
        )
        self.assertEqual(out["warnings"]["out_of_dict"], 1)

    def test_code_with_desc_form_normalized(self):
        idx = _dict_index()
        reply = '{"rows":[{"code":"06-11-0010 Framing Labor","amount":100}]}'
        out = parse_stage2(reply, idx)
        self.assertEqual(out["rows"][0]["code"], "06-11-0010")
        self.assertEqual(out["warnings"]["out_of_dict"], 0)

    def test_bad_json_flagged(self):
        out = parse_stage2("not json", _dict_index())
        self.assertEqual(out["rows"], [])
        self.assertTrue(out["warnings"]["bad_json"])


# ---------------------------------------------------------------------------
# prompt 形状
# ---------------------------------------------------------------------------


class PromptShapeTest(unittest.TestCase):
    def test_stage1_text_appends_content_and_flow_amount(self):
        msgs = build_stage1_prompt_text("INV-001 concrete $500", 1000)
        self.assertEqual(msgs[0]["role"], "system")
        self.assertIn("INV-001 concrete $500", msgs[-1]["content"])
        self.assertIn("JSON", msgs[-1]["content"])
        # ★告知流程金额 + 要求各笔之和=该总额 + 每笔 project。
        self.assertIn("1000", msgs[-1]["content"])
        self.assertIn("project", msgs[-1]["content"])

    def test_stage1_vision_includes_flow_amount(self):
        prompt = build_stage1_prompt_vision(1234.5)
        self.assertIn("1234.50", prompt)
        self.assertIn("各笔 amount 之和必须严格", prompt)

    def test_stage2_has_candidates_items_flow_amount_and_json(self):
        items = [
            CostItem(
                desc="concrete bag",
                project="924 Magnolia Dr",
                division="03",
                category="混凝土",
                location="室内",
                amount_incl_tax=500.0,
            )
        ]
        msgs = build_stage2_messages(_dict_index(), items, 1000)
        user = msgs[-1]["content"]
        self.assertIn("03-30-0010", user)  # 候选块
        self.assertIn("0. concrete bag", user)  # 编号明细
        self.assertIn("项目924 Magnolia Dr", user)  # 明细带项目
        self.assertIn("含税金额500.00", user)
        self.assertIn("1000", user)  # 本流程总金额
        self.assertIn("project", user)  # 每行带 project
        self.assertIn("JSON", user)


# ---------------------------------------------------------------------------
# analyze_one 两段串接(假 fn)
# ---------------------------------------------------------------------------


class AnalyzeOneTest(unittest.TestCase):
    def test_text_two_stage(self):
        idx = _dict_index()
        stage1_json = (
            '{"total":600,"items":['
            '{"desc":"concrete","division":"03","category":"混凝土","location":"室内","amount_incl_tax":500},'
            '{"desc":"wiring","division":"26","category":"电气","location":"室内","amount_incl_tax":100}]}'
        )
        stage2_json = (
            '{"rows":[{"code":"03-30-0010","amount":500,"location":"室内"},'
            '{"code":"26-05-0010","amount":100,"location":"室内"}],"total":600,"advice":"价格合理"}'
        )
        calls = {"n": 0}

        def chat_fn(messages):
            calls["n"] += 1
            return stage1_json if calls["n"] == 1 else stage2_json

        out = analyze_one({"kind": "text", "text": "some invoice"}, idx, 600, chat_fn=chat_fn)
        self.assertNotIn("error", out)
        self.assertEqual(len(out["items"]), 2)
        self.assertEqual({r["code"] for r in out["rows"]}, {"03-30-0010", "26-05-0010"})
        self.assertEqual(out["total"], 600.0)
        self.assertEqual(out["advice"], "价格合理")
        self.assertEqual(calls["n"], 2)  # 段一 + 段二各一次

    def test_image_two_stage_uses_vision(self):
        idx = _dict_index()
        stage1_json = (
            '{"total":500,"items":[{"desc":"concrete","division":"03","category":"混凝土",'
            '"location":"室内","amount_incl_tax":500}]}'
        )
        stage2_json = '{"rows":[{"code":"03-30-0010","amount":500,"location":"室内"}],"total":500,"advice":"ok"}'
        seen = {}

        def vision_fn(image_bytes, prompt):
            seen["prompt"] = prompt
            return stage1_json

        def chat_fn(messages):
            return stage2_json

        # payload 直接给 images(避免真读盘); _read_bytes 会 open 路径 → 用真临时文件。
        import os
        import tempfile

        fd, tmp = tempfile.mkstemp(suffix=".png")
        os.write(fd, b"\x89PNG fake")
        os.close(fd)
        try:
            out = analyze_one(
                {"kind": "image", "images": [tmp]}, idx, 500, vision_fn=vision_fn, chat_fn=chat_fn
            )
        finally:
            os.unlink(tmp)
        self.assertNotIn("error", out)
        # vision_fn 确被调用(prompt 已捕获)+ 流程金额已写进视觉 prompt。
        self.assertIn("室外红线", seen["prompt"])
        self.assertIn("500", seen["prompt"])
        self.assertEqual(
            out["rows"],
            [{"project": "", "code": "03-30-0010", "amount": 500.0, "location": "室内"}],
        )

    def test_empty_payload_returns_error(self):
        out = analyze_one({"kind": "empty"}, _dict_index(), chat_fn=lambda m: "{}")
        self.assertIn("error", out)
        self.assertEqual(out["rows"], [])

    def test_stage1_no_items_returns_error_not_raise(self):
        out = analyze_one({"kind": "text", "text": "x"}, _dict_index(), chat_fn=lambda m: "{}")
        self.assertIn("error", out)


# ---------------------------------------------------------------------------
# 落地: apply_ai_cost_split(真 SplitEngine)
# ---------------------------------------------------------------------------


def _proj_index() -> ProjectIndex:
    return ProjectIndex(
        [
            Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True),
            Project("S2", "9 Oak Avenue", door_number="9", is_parent=True),
        ]
    )


def _rec(rid, addr, amount="100", **extra):
    raw = {"sw_project_addr": addr, "amount": amount}
    raw.update(extra)
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw))


def _leaves(rows):
    parents = {r.parent_row_id for r in rows if r.parent_row_id}
    return [r for r in rows if r.row_id not in parents]


class ApplyAiCostSplitTest(unittest.TestCase):
    def _engine(self):
        return SplitEngine(_proj_index(), _dict_index())

    def test_single_code_lands_l0_anchored_to_flow_amount(self):
        eng = self._engine()
        rec = _rec(70, "924 Magnolia Dr", amount="200")  # 流程额 200
        eng.auto_split(rec)
        # AI 给单笔 500, 流程额 200 → 差 -300 吸收到唯一一行 → 该行 = 200 = 流程额。
        res = apply_ai_cost_split(
            eng, 70, [{"code": "03-30-0010", "amount": 500, "location": "室内"}], record=rec
        )
        self.assertEqual(res["ok"], True)
        self.assertEqual(res["leaf_count"], 1)
        self.assertEqual(res["project_count"], 1)
        self.assertEqual(res["anchored_total"], 200.0)
        rows = eng.rows_by_record[70]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].level, 0)  # 单码 → 无需拆分行
        self.assertEqual(rows[0].cost_code, "03-30-0010")
        # ★锚流程额: Σ叶子 == flow_amount(200), 不是 AI 的 500。
        self.assertEqual(rows[0].split_amount, 200.0)
        # 识别码贴上(用户确认 → state=user)。
        self.assertEqual(rows[0].recognized_cost_code, "03-30-0010")
        self.assertEqual(rows[0].recognized_cost_code_state, "user")

    def test_multi_code_lands_l3_sum_equals_flow_amount(self):
        eng = self._engine()
        rec = _rec(71, "924 Magnolia Dr", amount="1000")  # 流程额 1000
        eng.auto_split(rec)
        # AI 两笔合 990(同一项目, 无 project 字段 → 默认组) → 差 +10 吸收到末项 → Σ=1000。
        ai_rows = [
            {"code": "03-30-0010", "amount": 500, "location": "室内"},
            {"code": "06-11-0010", "amount": 490, "location": "室外红线场内"},
        ]
        res = apply_ai_cost_split(eng, 71, ai_rows, record=rec)
        self.assertEqual(res["ok"], True)
        self.assertEqual(res["leaf_count"], 2)
        self.assertEqual(res["project_count"], 1)
        self.assertEqual(res["anchored_total"], 1000.0)
        rows = eng.rows_by_record[71]
        levels = sorted(r.level for r in rows)
        self.assertEqual(levels, [1, 3, 3])  # 流程行 + 2 拆分科目行
        leaves = _leaves(rows)
        self.assertEqual({r.cost_code for r in leaves}, {"03-30-0010", "06-11-0010"})
        # ★Σ叶子 == flow_amount(1000): 差 10 吸收到末项(06-11-0010: 490→500)。
        self.assertEqual(round(sum(r.split_amount for r in leaves), 2), 1000.0)
        self.assertEqual(len(leaves), 2)
        last = next(r for r in leaves if r.cost_code == "06-11-0010")
        self.assertEqual(last.split_amount, 500.0)  # 490 + 余数 10
        # 流程行汇总 = Σ叶子 = 流程额。
        l1 = next(r for r in rows if r.level == 1)
        self.assertEqual(l1.split_amount, 1000.0)
        # 识别码都贴上(state=user)。
        self.assertTrue(all(r.recognized_cost_code_state == "user" for r in leaves))
        self.assertEqual({r.recognized_cost_code for r in leaves}, {"03-30-0010", "06-11-0010"})

    def test_multi_project_lands_two_branches(self):
        # ★多项目(rows 含 project A/B)→ rebuild 出两个项目的叶子, 各项目识别名回填。
        eng = self._engine()
        rec = _rec(75, "924 Magnolia Dr", amount="1000")  # 流程额 1000
        eng.auto_split(rec)
        ai_rows = [
            {"project": "924 Magnolia Dr", "code": "03-30-0010", "amount": 600, "location": "室内"},
            {"project": "9 Oak Avenue", "code": "06-11-0010", "amount": 400, "location": "室内"},
        ]
        res = apply_ai_cost_split(eng, 75, ai_rows, record=rec, flow_amount=1000)
        self.assertEqual(res["ok"], True)
        self.assertEqual(res["leaf_count"], 2)
        self.assertEqual(res["project_count"], 2)  # 两个 branch
        self.assertEqual(res["anchored_total"], 1000.0)
        rows = eng.rows_by_record[75]
        leaves = _leaves(rows)
        self.assertEqual(len(leaves), 2)
        # 两项目各落一条叶子, project_name = 各自项目名。
        self.assertEqual({r.project_name for r in leaves}, {"924 Magnolia Dr", "9 Oak Avenue"})
        # 各项目识别名回填(set_recognized_project: 命中主数据 → 主数据名; 非空)。
        self.assertTrue(all((r.recognized_project_name or "").strip() for r in leaves))
        self.assertTrue(all(r.recognized_project_state == "user" for r in leaves))
        # Σ叶子 == flow_amount(1000)。
        self.assertEqual(round(sum(r.split_amount for r in leaves), 2), 1000.0)
        # 识别码都贴上。
        self.assertEqual({r.cost_code for r in leaves}, {"03-30-0010", "06-11-0010"})

    def test_flow_amount_param_overrides_record_amount(self):
        # flow_amount 参数优先于 record.amount。
        eng = self._engine()
        rec = _rec(76, "924 Magnolia Dr", amount="200")  # record 是 200
        eng.auto_split(rec)
        res = apply_ai_cost_split(
            eng,
            76,
            [{"code": "03-30-0010", "amount": 500, "location": "室内"}],
            record=rec,
            flow_amount=900,  # 参数 900 优先
        )
        self.assertEqual(res["anchored_total"], 900.0)
        rows = eng.rows_by_record[76]
        self.assertEqual(rows[0].split_amount, 900.0)  # 锚到参数 900, 非 record 200

    def test_empty_code_rows_also_land(self):
        # ★空码也落账(标待人工填码), 不再被丢弃。
        eng = self._engine()
        rec = _rec(72, "924 Magnolia Dr", amount="623")
        eng.auto_split(rec)
        res = apply_ai_cost_split(
            eng,
            72,
            [
                {"code": "03-30-0010", "amount": 500, "location": "室内"},
                {"code": "", "amount": 123, "location": "室内"},
            ],
            record=rec,
        )
        self.assertEqual(res["ok"], True)
        self.assertEqual(res["leaf_count"], 2)  # 空码也落 → 2 条叶子
        rows = eng.rows_by_record[72]
        leaves = _leaves(rows)
        self.assertEqual(len(leaves), 2)
        codes = sorted(r.cost_code for r in leaves)
        self.assertEqual(codes, ["", "03-30-0010"])  # 空码叶子保留
        # Σ叶子 == flow_amount(623 = 500 + 123, 无需吸收)。
        self.assertEqual(round(sum(r.split_amount for r in leaves), 2), 623.0)

    def test_no_rows_returns_not_ok(self):
        eng = self._engine()
        rec = _rec(73, "924 Magnolia Dr")
        eng.auto_split(rec)
        res = apply_ai_cost_split(eng, 73, [], record=rec)
        self.assertFalse(res["ok"])


# ---------------------------------------------------------------------------
# read_attachment_payload(分流)
# ---------------------------------------------------------------------------


class ReadAttachmentPayloadTest(unittest.TestCase):
    def test_empty_path(self):
        self.assertEqual(read_attachment_payload(""), {"kind": "empty"})

    def test_image_extension(self):
        out = read_attachment_payload("/tmp/receipt.png")
        self.assertEqual(out, {"kind": "image", "images": ["/tmp/receipt.png"]})

    def test_csv_structured_to_text(self):
        import csv
        import os
        import tempfile

        fd, tmp = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows([["item", "amount"], ["concrete", "500"]])
        try:
            out = read_attachment_payload(tmp)
        finally:
            os.unlink(tmp)
        self.assertEqual(out["kind"], "text")
        self.assertIn("concrete", out["text"])
        self.assertIn("500", out["text"])

    def test_txt_digital_text(self):
        import os
        import tempfile

        fd, tmp = tempfile.mkstemp(suffix=".txt")
        os.write(fd, b"Invoice INV-001 concrete $500")
        os.close(fd)
        try:
            out = read_attachment_payload(tmp)
        finally:
            os.unlink(tmp)
        self.assertEqual(out["kind"], "text")
        self.assertIn("INV-001", out["text"])


if __name__ == "__main__":
    unittest.main()
