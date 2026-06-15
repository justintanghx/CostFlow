"""大改造III F-M7: 本地结构化速答(免LLM) + 知识库 + ai_chat local-first 单测。"""

from __future__ import annotations

from costflow.db import Database
from costflow.services import knowledge
from costflow.services.ai_chat import answer
from costflow.services.local_query import answer_locally

_FACTS = {
    "按项目按科目": {
        "560 Madrone": {
            "06-12-0000": {"desc": "框架", "budget": 1000.0, "dynamic": 1500.0, "incurred": 1200.0},
            "09-20-0000": {"desc": "外墙", "budget": 2000.0, "dynamic": 1800.0, "incurred": 1700.0},
        }
    }
}


def test_over_budget_query():
    out = answer_locally("哪些科目超预算了？", _FACTS)
    assert out is not None and "06-12-0000" in out and "超预算" in out
    assert "09-20-0000" not in out  # 没超的不列


def test_budget_total_query():
    out = answer_locally("预算合计是多少", _FACTS)
    assert out is not None and "3,000.00" in out


def test_open_question_returns_none():
    assert answer_locally("帮我分析一下这个项目的风险", _FACTS) is None


def test_ai_chat_answers_locally_without_model():
    # 没有 provider / model_caller, 但本地速答能处理 → 直接给答案(不报"未启用")。
    out = answer("有没有超预算的科目？", _FACTS)
    assert "06-12-0000" in out


def test_ai_chat_falls_back_when_local_cannot():
    out = answer("写一首关于成本的诗", _FACTS)  # 本地答不了, 无模型 → "未启用"提示
    assert "本地 AI 未启用" in out


def test_knowledge_add_and_search(tmp_path):
    db = Database(str(tmp_path / "k.db"))
    rid = knowledge.add_note(
        db, "560 项目 06-12 超预算需关注", title="超预算", tags="560", author="me"
    )
    assert rid and rid > 0
    hits = knowledge.search_notes(db, "超预算")
    assert hits and hits[0]["id"] == rid
    ctx = knowledge.kb_context_for(db, "超预算")
    assert "知识库相关笔记" in ctx and "06-12" in ctx
    db.close()
