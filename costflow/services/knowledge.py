"""本地知识库(大改造III F-M7): 经 ``KnowledgeBaseDAO`` 存/取对话笔记(可共享 + 简单检索 RAG)。

owner req4: 对话形成记忆 + 知识库, 用户间共享。本地这层只做"存到本机库 + 子串检索拼上下文";
跨用户共享走云同步(现有 sync 机制可后续接), 强脑深度分析延后。纯服务层(吃 db), 可单测。
"""

from __future__ import annotations

from typing import List, Optional


def add_note(db, content, *, title: str = "", tags: str = "", author: str = "") -> Optional[int]:
    """记一条知识库笔记; 返回 id(空内容/无 db → None)。"""
    if db is None or not str(content or "").strip():
        return None
    from costflow.db import KnowledgeBaseDAO

    return KnowledgeBaseDAO(db).add(
        str(content), title=str(title), tags=str(tags), author=str(author)
    )


def search_notes(db, query, *, limit: int = 10) -> List[dict]:
    if db is None:
        return []
    from costflow.db import KnowledgeBaseDAO

    return KnowledgeBaseDAO(db).search(str(query or ""), limit=limit)


def kb_context_for(db, question, *, limit: int = 3) -> str:
    """检索与问题相关的知识库条目拼成上下文(RAG 简版, 子串检索)。可塞进 chat 的 facts。"""
    notes = search_notes(db, question, limit=limit)
    if not notes:
        return ""
    lines = ["知识库相关笔记："]
    for n in notes:
        title = str(n.get("title") or "").strip()
        body = str(n.get("content") or "")[:200]
        lines.append(f"- {title + '：' if title else ''}{body}")
    return "\n".join(lines)
